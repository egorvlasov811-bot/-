"""Снимочный бэктест NHL/NBA: value по снимкам, гипотетический winrate/ROI,
CLI backtest --sport nhl; футбольный backtest не тронут."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from footy import cli, line_backtest as lb

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)
TAKEN = (NOW - timedelta(days=1)).isoformat()


def _seed(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT);
    CREATE TABLE nhl_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT,
      side TEXT, point TEXT, fair REAL, best REAL, ru REAL);
    CREATE TABLE nhl_results (game_id INTEGER PRIMARY KEY, hg INTEGER, ag INTEGER,
      last_period TEXT, p1 INTEGER, p2 INTEGER, p3 INTEGER);
    CREATE TABLE nba_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT);
    CREATE TABLE nba_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT,
      side TEXT, point TEXT, fair REAL, best REAL, ru REAL);
    CREATE TABLE nba_results (game_id INTEGER PRIMARY KEY, hs INTEGER, as_ INTEGER);
    """)
    db.execute("INSERT INTO nhl_snapshots VALUES (1, ?, 7, 'H', 'A', ?)", (TAKEN, TAKEN))
    # value: fair .60 × 2.0 = +20%; не value: .50 × 1.9 = −5%
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'totals', 'over', '5.5', .60, 2.0, 2.0)")
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .50, 1.9, 1.9)")
    db.execute("INSERT INTO nhl_results VALUES (7, 4, 2, 'REG', 1, 1, 2)")
    db.execute("INSERT INTO nba_snapshots VALUES (1, ?, 9, 'B', 'W', ?)", (TAKEN, TAKEN))
    db.execute("INSERT INTO nba_lines VALUES (1, 9, 'totals', 'over', '218.5', .58, 1.95, 1.95)")
    db.execute("INSERT INTO nba_results VALUES (9, 120, 102)")
    db.commit()
    return db


def test_run_nhl_value_and_winrate(tmp_path):
    path = str(tmp_path / "bt.db")
    _seed(path).close()
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    rep = lb.run(db, days=30, sport="nhl", now=NOW)
    assert rep["snapshots_obs"] == 2 and rep["games"] == 1
    assert rep["value_n"] == 1
    assert abs(rep["avg_ev_all"] - (0.20 - 0.05) / 2) < 1e-9
    assert abs(rep["value_avg_ev"] - 0.20) < 1e-9
    assert rep["winrate"] == 1.0 and rep["roi"] == 1.0   # ТБ 5.5 при 6 голах, кэф 2.0
    assert rep["by_market"]["totals"]["w"] == 1
    text = lb.render(rep)
    assert "СНИМОЧНЫЙ БЭКТЕСТ NHL" in text and "winrate 100.0%" in text


def test_run_nba_and_no_results(tmp_path):
    path = str(tmp_path / "bt.db")
    db = _seed(path)
    rep = lb.run(db, days=30, sport="nba", now=NOW)
    assert rep["value_n"] == 1 and rep["winrate"] == 1.0  # 222 очка > 218.5
    db.execute("DELETE FROM nba_results")
    db.commit()
    rep = lb.run(db, days=30, sport="nba", now=NOW)
    assert rep["value_n"] == 1 and rep["winrate"] is None and rep["value_unknown"] == 1
    import pytest
    with pytest.raises(ValueError):
        lb.run(db, sport="football")


def test_dedup_one_bet_per_outcome(tmp_path):
    path = str(tmp_path / "bt.db")
    db = _seed(path)
    # второй снимок того же исхода через час — тоже value
    t2 = (NOW - timedelta(days=1) + timedelta(hours=1)).isoformat()
    db.execute("INSERT INTO nhl_snapshots VALUES (2, ?, 7, 'H', 'A', ?)", (t2, t2))
    db.execute("INSERT INTO nhl_lines VALUES (2, 7, 'totals', 'over', '5.5', .62, 2.05, 2.05)")
    db.commit()
    rep = lb.run(db, days=30, sport="nhl", now=NOW)
    assert rep["value_n"] == 2 and rep["bets_n"] == 1   # наблюдений 2, ставка 1
    assert rep["value_decided"] == 1 and rep["pnl_units"] == 1.0  # по первому снимку (2.0)


def test_cli_backtest_sport_routing(tmp_path, capsys):
    path = str(tmp_path / "bt.db")
    _seed(path).close()
    rc = cli.main(["backtest", "--sport", "nhl", "--days", "30", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "СНИМОЧНЫЙ БЭКТЕСТ NHL" in out
    rc = cli.main(["backtest", "--sport", "nba", "--db", path, "--json"])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and rep["value_n"] == 1
    # футбол без CSV — подсказка, не падение
    rc = cli.main(["backtest"])
    assert rc == 2 and "CSV" in capsys.readouterr().out
