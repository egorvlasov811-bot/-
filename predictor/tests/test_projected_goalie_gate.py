"""Спека 24.12: дифференцированный projected-гейт NHL strategy: confirmed→1.0,
projected+EV>=15%→0.80, projected+EV<15%→0.9, unknown→0.85, out→жёсткий блок;
идемпотентный ref.goalie_gate (g_padj/g_ev), premium/NBA не трогаются;
floor g_ev>=0; сосуществование с overheated-тенью."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from footy import team_form, vbank

NOW = datetime.now(timezone.utc)
DAY = NOW.date().isoformat()
KO = (NOW + timedelta(hours=2)).isoformat()


def _db(tmp_path):
    db = vbank.connect(str(tmp_path / "pg.db"))
    db.executescript(team_form.SCHEMA)
    return db


def _form(db, status, team="H"):
    db.execute("INSERT OR REPLACE INTO nhl_team_form (team, taken_at, goalie_status, "
               "goalie, winning_streak, win_rate_l10, losing_streak, b2b_flag) "
               "VALUES (?,?,?,?,0,0.5,0,0)", (team, NOW.isoformat(), status, "Goalie X"))
    db.commit()


def _cand(db, padj=0.80, price=1.50, market="ml", side="home",
          label="Победа H", conf=True):
    ref = json.dumps({"k": "us", "sp": "hockey", "conf": conf,
                      "key": [market, side, ""]})
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (DAY, KO, "H", "A", label, "outcome", "hockey",
                padj, padj, price, "pari", padj * price - 1, ref, KO, "ru"))
    db.commit()


def _ref(db):
    return json.loads(db.execute("SELECT ref FROM vbank_cands").fetchone()[0])


def test_confirmed_no_change(tmp_path):
    db = _db(tmp_path)
    _form(db, "confirmed")
    _cand(db)
    vbank._update_goalie_gate(db, DAY)
    r = _ref(db)
    assert r["goalie_gate"] == 1.0 and "g_padj" not in r
    assert vbank.decide(db, now=NOW) == 1


def test_projected_low_ev_09(tmp_path):
    db = _db(tmp_path)
    _form(db, "projected")
    _cand(db, padj=0.70, price=1.5714285714)   # EV ≈ +10% < 15%
    vbank._update_goalie_gate(db, DAY)
    r = _ref(db)
    assert r["goalie_gate"] == 0.9
    assert r["g_padj"] == pytest.approx(0.70 * 0.9)


def test_projected_high_ev_08(tmp_path):
    db = _db(tmp_path)
    _form(db, "projected")
    _cand(db, padj=0.80, price=1.50)           # EV +20% >= 15%
    vbank._update_goalie_gate(db, DAY)
    r = _ref(db)
    assert r["goalie_gate"] == 0.80
    assert r["g_padj"] == pytest.approx(0.64)
    assert r["g_ev"] >= 0                      # floor


def test_unknown_085(tmp_path):
    db = _db(tmp_path)
    _form(db, "unknown")
    _cand(db)
    vbank._update_goalie_gate(db, DAY)
    assert _ref(db)["goalie_gate"] == 0.85


def test_out_hard_block_even_high_ev(tmp_path):
    db = _db(tmp_path)
    _form(db, "out")
    _cand(db, padj=0.85, price=1.53)           # EV +30%
    vbank._update_goalie_gate(db, DAY)
    assert _ref(db)["goalie_gate"] == "out"
    assert vbank.decide(db, now=NOW) == 0
    assert db.execute("SELECT used FROM vbank_cands").fetchone()[0] == 0


def test_idempotent_no_double_multiplier(tmp_path):
    db = _db(tmp_path)
    _form(db, "projected")
    _cand(db, padj=0.80, price=1.50)
    vbank._update_goalie_gate(db, DAY)
    first = _ref(db)["g_padj"]
    vbank._update_goalie_gate(db, DAY)
    vbank._update_goalie_gate(db, DAY)
    assert _ref(db)["g_padj"] == pytest.approx(first)   # не 0.64*0.8*0.8


def test_projected_and_overheated_coexist_floor(tmp_path):
    db = _db(tmp_path)
    _form(db, "projected")
    db.execute("UPDATE nhl_team_form SET winning_streak=3, win_rate_l10=0.8")
    db.commit()
    _cand(db, padj=0.80, price=1.70, market="team_totals_p1", side="team1_over",
          label="ИТБ H 0.5 (1-й период)")
    db.execute("UPDATE vbank_cands SET ref=?",
               (json.dumps({"k": "extra", "sp": "hockey", "conf": True,
                            "market": "team_totals_p1", "side": "team1_over",
                            "point": "0.5"}),))
    db.commit()
    assert vbank.check_overheated(db, DAY) == 1
    vbank._update_goalie_gate(db, DAY)
    r = _ref(db)
    assert r["goalie_gate"] == 0.80            # оба применяются независимо
    assert r["g_ev"] >= 0
    ev_db = db.execute("SELECT ev, overheated FROM vbank_cands").fetchone()
    assert ev_db["ev"] == pytest.approx(0.80 * 1.70 - 1)   # EV в БД не тронут
    assert ev_db["overheated"] == 1
