"""Спека 22.12: периодный blend-сид 0.5 в calibration_params (EV снижается),
порог EV NHL 5% (нога 6% проходит), fact-check гейты отбора premium/strategy
(B2B+travel>1000, серия≥3 — блок; вратарь не confirmed — confidence ×0.9);
регрессия: NBA strategy не затронут fact-гейтами."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from footy import extra_markets, team_form, vbank

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
KO = "2026-12-23T01:00:00Z"


def _db(tmp_path):
    db = vbank.connect(str(tmp_path / "ff.db"))
    db.executescript(team_form.SCHEMA)
    db.executescript(team_form.NBA_SCHEMA)
    return db


def _nba_form(db, team, **cols):
    names = ["team", "taken_at"] + list(cols)
    ph = ", ".join("?" * len(names))
    db.execute(f"INSERT INTO nba_team_form ({', '.join(names)}) VALUES ({ph})",
               (team, NOW.isoformat(), *cols.values()))
    db.commit()


def _form(db, team, **cols):
    names = ["team", "taken_at"] + list(cols)
    ph = ", ".join("?" * len(names))
    db.execute(f"INSERT INTO nhl_team_form ({', '.join(names)}) VALUES ({ph})",
               (team, NOW.isoformat(), *cols.values()))
    db.commit()


def _cand(db, sport="hockey", market="ml", side="home", padj=0.62, price=1.71,
          home="H", away="A"):
    ref = json.dumps({"k": "us", "sp": sport, "conf": True,
                      "key": [market, side, ""]})
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (KO[:10], KO, home, away, f"{market} {side}", "outcome", sport,
                padj, padj, price, "pari", padj * price - 1, ref, KO, "ru"))
    db.commit()


def test_period_blend_seed_in_calibration_and_ev_lowered(tmp_path, monkeypatch):
    from footy import calibration
    monkeypatch.setenv("FOOTY_BANK", "1")
    db = _db(tmp_path)
    db.executescript(extra_markets.SCHEMA)
    calibration._ensure(db)
    assert calibration.get_blend("hockey", db, "totals_p1") == 0.5
    row = db.execute("SELECT blend FROM calibration_params "
                     "WHERE sport='NHL' AND market='totals_p1'").fetchone()
    assert row["blend"] == 0.5
    db.execute("INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, market, "
               "side, point, fair, ru, ev, home, away, start) "
               "VALUES ('hockey','g1',?,'totals_p1','over','0.5',0.47,1.9,?, 'H','A',?)",
               (KO, round(0.47 * 1.9 - 1, 4), KO))
    db.commit()
    monkeypatch.setattr("footy.rolling_form.leg_estimate",
                        lambda db, leg, home, away, window=5: {"adj": 0.94})
    monkeypatch.setattr(vbank, "decide", lambda db, now=None: 0)
    v = SimpleNamespace(game=SimpleNamespace(home="H", away="A", start=KO),
                        bets=[], ru_odds={})
    vbank.record_us("hockey", v, db)
    r = db.execute("SELECT padj, ev FROM vbank_cands WHERE src='ru'").fetchone()
    assert r["padj"] == pytest.approx(0.5 * 0.94 + 0.5 * 0.47)
    assert r["ev"] == pytest.approx(0.705 * 1.9 - 1)
    assert r["ev"] < 0.94 * 1.9 - 1        # ниже, чем без снижения доверия


def test_nhl_ev_6_passes_gate_but_not_at_8(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _cand(db, padj=0.684, price=1.55)       # EV = +6.0%, кэф в коридоре ml
    c = dict(db.execute("SELECT * FROM vbank_cands").fetchone())
    assert vbank._sand_ok(c) is True
    monkeypatch.setitem(vbank.SPORT_MIN_EV, "hockey", 0.08)
    assert vbank._sand_ok(c) is False       # при старом пороге 8% — отсев
    monkeypatch.setitem(vbank.SPORT_MIN_EV, "hockey", 0.05)
    assert vbank.decide(db, now=NOW) == 1   # flat 1% и пол 1.4 сохранены
    r = db.execute("SELECT stake, note FROM coupons WHERE source='bank'").fetchone()
    assert r["note"] == "single" and r["stake"] == 100.0


def test_fact_b2b_travel_blocks_backed_team_only(tmp_path):
    db = _db(tmp_path)
    _form(db, "H", b2b_flag=1, travel_km=1500, goalie_status="confirmed")
    ok, reason, _ = vbank.check_fact_filters(db, "H", "A", "home", NOW)
    assert ok is False and "B2B+travel" in reason
    assert vbank.check_fact_filters(db, "H", "A", "away", NOW)[0] is True
    _cand(db, side="home", padj=0.80, price=1.55)
    assert vbank.decide(db, now=NOW) == 0   # усталая команда — не ставим
    db.execute("DELETE FROM nhl_team_form")
    db.commit()
    assert vbank.decide(db, now=NOW) == 1   # без fact-строки та же нога проходит


def test_fact_losing_streak_blocks(tmp_path):
    db = _db(tmp_path)
    _form(db, "H", losing_streak=3, goalie_status="confirmed")
    ok, reason, _ = vbank.check_fact_filters(db, "H", "A", "home", NOW)
    assert ok is False and "серия 3" in reason
    _cand(db, side="home", padj=0.80, price=1.55)
    assert vbank.decide(db, now=NOW) == 0
    db.execute("DELETE FROM nhl_team_form")
    db.commit()
    assert vbank.decide(db, now=NOW) == 1   # контроль: без серии нога проходит


def test_fact_goalie_unconfirmed_reduces_confidence(tmp_path):
    db = _db(tmp_path)
    _form(db, "H", goalie_status="projected")
    ok, reason, conf = vbank.check_fact_filters(db, "H", "A", "home", NOW)
    assert ok is True and conf == 0.9
    c = {"sport": "hockey", "home": "H", "away": "A", "padj": 0.80, "price": 1.50,
         "ref": json.dumps({"k": "us", "key": ["ml", "home", ""]})}
    vbank._apply_fact(db, [c], NOW)
    assert c["padj"] == pytest.approx(0.80)   # вратарский рез теперь в _goalie_gate
    assert not c["fact_blocked"]
    mult, block, _ = vbank._goalie_gate(db, c, NOW)
    assert mult == 0.9 and not block          # projected + EV<15% → старое ×0.9


def test_nba_strategy_clean_passes(tmp_path):
    db = _db(tmp_path)
    _nba_form(db, "H", b2b_flag=0, losing_streak=0)
    _cand(db, sport="basketball", market="totals", side="under",
          padj=0.70, price=1.60)   # EV +12%, totals/under — разрешён NBA
    assert vbank.decide(db, now=NOW) == 1   # чистая NBA-нога проходит


def test_nba_b2b_blocks(tmp_path):
    db = _db(tmp_path)
    _nba_form(db, "H", b2b_flag=1, losing_streak=0)   # travel у NBA нет
    ok, reason, _ = vbank.check_fact_filters(db, "H", "A", "home", NOW,
                                             sport="basketball")
    assert ok is False and reason == "B2B"
    # гейт проверяем на team-backed ноге: totals/under не имеет команды ноги
    c = {"sport": "basketball", "home": "H", "away": "A", "padj": 0.80,
         "price": 1.55, "ref": json.dumps({"k": "us", "key": ["ml", "home", ""]})}
    vbank._apply_fact(db, [c], NOW)
    assert c["fact_blocked"] is True
    db.execute("DELETE FROM nba_team_form")
    db.commit()
    c2 = dict(c)
    vbank._apply_fact(db, [c2], NOW)
    assert c2["fact_blocked"] is False   # контроль: без B2B не блокируется


def test_nba_streak_blocks(tmp_path):
    db = _db(tmp_path)
    _nba_form(db, "H", b2b_flag=0, losing_streak=4)
    ok, reason, _ = vbank.check_fact_filters(db, "H", "A", "home", NOW,
                                             sport="basketball")
    assert ok is False and "серия 4" in reason
    c = {"sport": "basketball", "home": "H", "away": "A", "padj": 0.80,
         "price": 1.55, "ref": json.dumps({"k": "us", "key": ["ml", "home", ""]})}
    vbank._apply_fact(db, [c], NOW)
    assert c["fact_blocked"] is True


def test_nba_no_goalie_reduction(tmp_path):
    db = _db(tmp_path)
    _nba_form(db, "H", b2b_flag=0, losing_streak=0)   # goalie_status у NBA нет
    ok, reason, conf = vbank.check_fact_filters(db, "H", "A", "home", NOW,
                                                sport="basketball")
    assert ok is True and conf == 1.0     # вратарский ×0.9 только для NHL
