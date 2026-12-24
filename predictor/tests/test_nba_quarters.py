"""Спека 24.12: четверти NBA из ESPN summary (linescores Q1..Q4) → nba_results
p1_h..p4_a; бэкфилл истории; quarters (totals_q1/spreads_q1) проходят в
кандидаты (halves остаются заблокированы); nba_sgp считает joint для quarters."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from footy import basketball_journal as bj, extra_markets, us_sgp, vbank
from footy.data import history, nba

NOW = datetime.now(timezone.utc)


def _summary(h=(30, 28, 31, 25), a=(22, 24, 26, 37)):
    return {"header": {"competitions": [{"competitors": [
        {"homeAway": "home", "linescores": [{"displayValue": str(x)} for x in h]},
        {"homeAway": "away", "linescores": [{"displayValue": str(x)} for x in a]}]}]}}


def test_fetch_nba_boxscore_returns_quarters(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "DEFAULT_DIR", str(tmp_path))
    q = nba.fetch_nba_boxscore(401910186, get=lambda url: _summary())
    assert q == {"p1_h": 30, "p1_a": 22, "p2_h": 28, "p2_a": 24,
                 "p3_h": 31, "p3_a": 26, "p4_h": 25, "p4_a": 37}
    assert nba.fetch_nba_boxscore(401910186, get=lambda url: _summary()) == q  # кэш
    assert nba.fetch_nba_boxscore(999, get=lambda url: {"header": {}}) is None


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
    monkeypatch.setattr(vbank, "decide", lambda db, now=None: 0)
    v = SimpleNamespace(game=SimpleNamespace(home="H", away="A", start=start),
                        bets=[], ru_odds={})
    vbank.record_us("basketball", v, db)
    markets = {r["bet"] and json.loads(r["ref"])["market"]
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
