"""Спека 22.12: тень-фильтр «перегретая атака» периодных ИТБ/ТБ (padj>=0.75,
ev>=0.20, команда серия>=3 побед или L10>=0.7) → vbank_cands.overheated;
НЕ гейт (used/отбор/EV в БД не меняются), отображаемый EV −30%; блок
«🔥 Перегретые атаки» и пометка в premium."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from footy import settle_loop, team_form, vbank

NOW = datetime.now(timezone.utc)
DAY = NOW.date().isoformat()
KO = (NOW + timedelta(hours=2)).isoformat()


def _db(tmp_path):
    db = vbank.connect(str(tmp_path / "oh.db"))
    db.executescript(team_form.SCHEMA)
    return db


def _form(db, team, winning_streak=3, win_rate_l10=0.8):
    db.execute("INSERT OR REPLACE INTO nhl_team_form (team, taken_at, winning_streak, "
               "win_rate_l10, losing_streak, b2b_flag, goalie_status) "
               "VALUES (?,?,?,?,0,0,'confirmed')",
               (team, NOW.isoformat(), winning_streak, win_rate_l10))
    db.commit()


def _cand(db, market="team_totals_p1", side="team1_over", label="ИТБ H 0.5 (1-й период)",
          padj=0.80, price=1.70):
    ref = json.dumps({"k": "extra", "sp": "hockey", "market": market,
                      "side": side, "point": "0.5", "conf": True})
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (DAY, KO, "H", "A", label, "goals", "hockey",
                padj, padj, price, "pari", padj * price - 1, ref, KO, "ru"))
    db.commit()


def test_overheated_flag_set_when_all_conditions(tmp_path):
    db = _db(tmp_path)
    _form(db, "H")
    _cand(db)
    assert vbank.check_overheated(db, DAY) == 1
    assert db.execute("SELECT overheated FROM vbank_cands").fetchone()[0] == 1
    # L10>=0.7 без серии побед тоже срабатывает
    db.execute("UPDATE nhl_team_form SET winning_streak=0, win_rate_l10=0.75")
    db.commit()
    assert vbank.check_overheated(db, DAY) == 1


def test_overheated_not_set_when_any_condition_fails(tmp_path):
    db = _db(tmp_path)
    _form(db, "H", winning_streak=0, win_rate_l10=0.5)   # холодная команда
    _cand(db)
    assert vbank.check_overheated(db, DAY) == 0
    _form(db, "H")                                       # горячая, но EV низкий
    db.execute("UPDATE vbank_cands SET padj=0.60, price=1.50, ev=0.60*1.50-1")
    db.commit()
    assert vbank.check_overheated(db, DAY) == 0
    db.execute("UPDATE vbank_cands SET padj=0.80, price=1.70, ev=0.80*1.70-1, "
               "bet='ИТМ H 0.5 (1-й период)'")           # не атакующая
    db.commit()
    assert vbank.check_overheated(db, DAY) == 0
    db.execute("UPDATE vbank_cands SET bet='ИТБ H 0.5'")  # не периодная
    db.execute("UPDATE vbank_cands SET ref=?",
               (json.dumps({"k": "extra", "market": "team_totals",
                            "side": "team1_over", "point": "0.5"}),))
    db.commit()
    assert vbank.check_overheated(db, DAY) == 0


def test_display_ev_reduced_30_but_db_unchanged(tmp_path):
    db = _db(tmp_path)
    _form(db, "H")
    _cand(db)
    vbank.check_overheated(db, DAY)
    ev_db = db.execute("SELECT ev FROM vbank_cands").fetchone()[0]
    assert ev_db == pytest.approx(0.80 * 1.70 - 1)      # EV в БД не тронут
    rows = settle_loop.premium_legs(db, DAY)
    text = settle_loop.render_premium_legs(rows)
    assert "🔥 перегрет" in text
    assert f"EV{ev_db * 0.7:+.1%}" in text              # отображаемый −30%
    block = settle_loop.render_overheated(rows)
    assert "🔥 Перегретые атаки" in block
    assert f"отображ. EV{ev_db * 0.7:+.1%}" in block


def test_overheated_is_not_a_gate(tmp_path):
    db = _db(tmp_path)
    _form(db, "H")
    _cand(db)
    before = db.execute("SELECT used, ev FROM vbank_cands").fetchone()
    vbank.check_overheated(db, DAY)
    after = db.execute("SELECT used, ev FROM vbank_cands").fetchone()
    assert (before["used"], before["ev"]) == (after["used"], after["ev"])
    assert vbank.decide(db, now=NOW) >= 1   # перегретая нога всё равно ставится
