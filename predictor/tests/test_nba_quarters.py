"""Спека 24.12: четверти NBA из ESPN summary (linescores Q1..Q4) → nba_results
p1_h..p4_a; бэкфилл истории; quarters (totals_q1/spreads_q1) проходят в
кандидаты (halves остаются заблокированы); nba_sgp считает joint для quarters."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from footy import basketball_journal as bj, extra_markets, funnel, us_sgp, vbank
from footy.data import history, nba

NOW = datetime.now(timezone.utc)


def _summary(h=(30, 28, 31, 25), a=(22, 24, 26, 37)):
    return {"header": {"competitions": [{"competitors": [
        {"homeAway": "home", "linescores": [{"displayValue": str(x)} for x in h]},
        {"homeAway": "away", "linescores": [{"displayValue": str(x)} for x in a]}]}]}}


def test_fetch_nba_quarters_returns_quarters(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "DEFAULT_DIR", str(tmp_path))
    calls = []

    def get(url):
        calls.append(url)
        return _summary()

    q = nba.fetch_nba_quarters(401910186, get=get)
    assert q == {"p1_h": 30, "p1_a": 22, "p2_h": 28, "p2_a": 24,
                 "p3_h": 31, "p3_a": 26, "p4_h": 25, "p4_a": 37}
    assert nba.fetch_nba_quarters(401910186, get=get) == q   # кэш
    assert len(calls) == 1                                   # повтор — без запроса
    assert nba.fetch_nba_quarters(999, get=lambda url: {"header": {}}) is None


def test_backfill_fills_old_results(tmp_path):
    db = bj.connect(str(tmp_path / "q.db"))
    db.execute("INSERT INTO nba_results (game_id, hs, as_) VALUES (1, 114, 109)")
    db.commit()
    assert db.execute("SELECT p1_h FROM nba_results").fetchone()[0] is None
    n = bj.backfill_quarters(db, fetch=lambda gid: nba.parse_quarters(_summary()))
    assert n == 1
    r = db.execute("SELECT p1_h, p1_a, p4_h, p4_a FROM nba_results").fetchone()
    assert (r["p1_h"], r["p1_a"], r["p4_h"], r["p4_a"]) == (30, 22, 25, 37)
    assert bj.backfill_quarters(db, fetch=lambda gid: None) == 0   # нет данных → NULL
    calls = []

    def fetch(gid):
        calls.append(gid)
        return nba.parse_quarters(_summary(h=(99, 99, 99, 99)))

    assert bj.backfill_quarters(db, fetch=fetch) == 0   # идемпотентность:
    assert calls == []                                  # заполненные не трогаем
    r = db.execute("SELECT p1_h, p4_a FROM nba_results").fetchone()
    assert (r["p1_h"], r["p4_a"]) == (30, 37)           # значения не перезатёрты


def test_quarters_pass_filter_halves_blocked(tmp_path, monkeypatch):
    db = vbank.connect(str(tmp_path / "c.db"))
    db.executescript(extra_markets.SCHEMA)
    start = (NOW.replace(hour=23)).isoformat()
    for market in ("totals_q1", "spreads_q1", "totals_h1"):
        db.execute("INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, "
                   "market, side, point, fair, ru, ev, home, away, start) "
                   "VALUES ('basketball','g1',?,?,?,?,0.55,1.9,0.045,'H','A',?)",
                   (NOW.isoformat(), market, "over", "55.5", start))
    db.commit()
    monkeypatch.setenv("FOOTY_BANK", "1")   # conftest глушит банк по умолчанию
    monkeypatch.setattr(vbank, "enabled", lambda: True)
    monkeypatch.setattr(vbank, "decide", lambda db, now=None: 0)
    v = SimpleNamespace(game=SimpleNamespace(home="H", away="A", start=start),
                        bets=[], ru_odds={})
    vbank.record_us("basketball", v, db)
    markets = {json.loads(r["ref"])["market"]
               for r in db.execute("SELECT ref FROM vbank_cands")}
    assert "totals_q1" in markets and "spreads_q1" in markets
    assert "totals_h1" not in markets      # halves по-прежнему заблокированы


def test_nba_sgp_joint_for_quarters():
    model = SimpleNamespace(p_over=lambda pred, line: 0.60,
                            p_cover=lambda pred, spread: 0.55)
    res = us_sgp.nba_sgp({}, [("totals_q1", "over", "55.5"),
                              ("spreads_q1", "home", "-1.5")], model)
    assert res.joint_prob == pytest.approx(0.60 * 0.55)
    assert len(res.legs) == 2


def test_outcome_grades_quarters():
    tp = (30, 22, 28, 24, 31, 26, 25, 37)
    per = (52, 52, 57, 62)
    assert bj.outcome("totals_q1", "over", "50.5", 114, 109,
                      periods=per, team_periods=tp) == 1
    assert bj.outcome("totals_q1", "under", "50.5", 114, 109,
                      periods=per, team_periods=tp) == -1
    assert bj.outcome("spreads_q1", "home", "-5.5", 114, 109,
                      periods=per, team_periods=tp) == 1   # 30-22=8 > 5.5
    assert bj.outcome("totals_q1", "over", "50.5", 114, 109) is None  # нет данных


def test_funnel_counts_quarters_separate_group(tmp_path):
    db = bj.connect(str(tmp_path / "f.db"))
    db.executescript(extra_markets.SCHEMA)
    db.executescript(funnel.SCHEMA)
    start = NOW.replace(hour=12, minute=0, second=0, microsecond=0).isoformat()
    db.execute("INSERT INTO nba_snapshots (taken_at, game_id, home, away, start) "
               "VALUES (?,1,'H','A',?)", (start, start))
    db.execute("INSERT INTO nba_results (game_id, hs, as_, p1_h, p1_a, p2_h, p2_a, "
               "p3_h, p3_a, p4_h, p4_a) VALUES (1,114,109,30,22,28,24,31,26,25,37)")
    for market, side, point in (("totals_q1", "over", "50.5"),
                                ("spreads_q1", "home", "-5.5")):
        db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, "
                   "point, fair, ru, ev, home, away, start) "
                   "VALUES ('basketball','hash1',?,?,?,?,0.55,1.9,0.045,'H','A',?)",
                   (start, market, side, point, start))
    db.commit()
    funnel.compute_funnel_stats(db, days=1, now=NOW)
    row = funnel.get(db, "nba", "totals_q1", "over")
    assert row is not None and row["n_closed"] == 1
    assert row["winrate"] == 1.0 and row["clv"] is None   # closing quarters неизвестен
    assert funnel.status(row) == "insufficient"           # n<30 → не гейт
    assert funnel.gate_block(db, "basketball", "totals_q1", "over") is False
    assert funnel.get(db, "nba", "spreads_q1", "home")["n_closed"] == 1
