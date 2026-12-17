"""Динамический планировщик снимков: snapshot-all запускается только при
матчах NHL/NBA со стартом через 1–3 ч; без матчей — 0 кредитов; ошибки API
логируются, прогон не падает."""
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone

from footy import cli, snapshot_scheduler as ss

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _db(path, games, now=NOW):
    """games: [(sport, hours_from_now, game_id)] — по снимку на игру."""
    db = sqlite3.connect(str(path))
    db.executescript("""
    CREATE TABLE nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT);
    CREATE TABLE nba_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT);
    """)
    for i, (sport, h, gid) in enumerate(games, 1):
        t = "nhl_snapshots" if sport == "nhl" else "nba_snapshots"
        start = (now + timedelta(hours=h)).isoformat().replace("+00:00", "Z")
        db.execute(f"INSERT INTO {t} VALUES (?,?,?,?,?,?)",
                   (i, now.isoformat(), gid, f"H{gid}", f"A{gid}", start))
    db.commit()
    db.close()
    return str(path)


class _P:
    def __init__(self, code=0):
        self.returncode = code
        self.stdout = "снимки: nhl=2, nba=1"
        self.stderr = ""


def _patch(monkeypatch, tmp_path, calls, code=0):
    monkeypatch.setattr(ss, "LOG", str(tmp_path / "dyn.log"))

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return _P(code)

    monkeypatch.setattr(ss.subprocess, "run", fake_run)


def test_runs_only_for_matches_in_1_3h_window(tmp_path, monkeypatch):
    path = _db(tmp_path / "s.db", [("nhl", 2, 1), ("nba", 5, 2)])
    calls = []
    _patch(monkeypatch, tmp_path, calls)
    rep = ss.run(path, now=NOW)
    assert rep["ran"] and rep["code"] == 0
    assert [m["sport"] for m in rep["matches"]] == ["nhl"]   # +5 ч — вне окна
    cmd, kw = calls[0]
    assert "snapshot-all" in cmd
    assert cmd[cmd.index("--sport") + 1] == "nhl,nba"
    assert cmd[cmd.index("--window") + 1] == "3"
    assert kw["env"]["FOOTY_ODDS_CACHE_TTL"] == "0"
    log = (tmp_path / "dyn.log").read_text()
    assert "запускаю snapshot-all" in log and "код 0" in log and "МСК" in log


def test_no_matches_no_api_call(tmp_path, monkeypatch):
    path = _db(tmp_path / "s.db", [("nhl", 5, 1), ("nba", 0.5, 2)])
    calls = []
    _patch(monkeypatch, tmp_path, calls)
    rep = ss.run(path, now=NOW)
    assert not rep["ran"] and rep["matches"] == [] and calls == []
    assert "0 кредитов" in (tmp_path / "dyn.log").read_text()


def test_window_boundaries_and_latest_snapshot_per_game(tmp_path, monkeypatch):
    # +1 и +3 ч — в окне; +0.9 и +3.1 — вне; у игры 1 старый снимок +5 ч
    # и свежий +2 ч — считается один раз по последнему снимку
    path = _db(tmp_path / "s.db",
               [("nhl", 5, 1), ("nhl", 2, 1), ("nba", 1, 2),
                ("nba", 3, 3), ("nhl", 0.9, 4), ("nba", 3.1, 5)])
    calls = []
    _patch(monkeypatch, tmp_path, calls)
    rep = ss.run(path, now=NOW)
    assert len(rep["matches"]) == 3
    assert {(m["sport"], m["home"]) for m in rep["matches"]} == \
        {("nhl", "H1"), ("nba", "H2"), ("nba", "H3")}


def test_api_error_logged_not_raised(tmp_path, monkeypatch):
    path = _db(tmp_path / "s.db", [("nhl", 2, 1)])
    calls = []
    _patch(monkeypatch, tmp_path, calls, code=1)
    rep = ss.run(path, now=NOW)
    assert rep["ran"] and rep["code"] == 1
    assert "код 1" in (tmp_path / "dyn.log").read_text()

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1800)

    monkeypatch.setattr(ss.subprocess, "run", boom)
    rep = ss.run(path, now=NOW)
    assert rep["ran"] and rep["code"] == -1
    assert "не выполнен" in (tmp_path / "dyn.log").read_text()


def test_missing_tables_skipped(tmp_path, monkeypatch):
    path = str(tmp_path / "empty.db")
    sqlite3.connect(path).close()
    calls = []
    _patch(monkeypatch, tmp_path, calls)
    rep = ss.run(path, now=NOW)
    assert not rep["ran"] and calls == []


def test_cli_snapshot_scheduler(tmp_path, monkeypatch, capsys):
    now = datetime.now(timezone.utc)
    path = _db(tmp_path / "cli.db", [("nhl", 2, 1)], now=now)
    calls = []
    _patch(monkeypatch, tmp_path, calls)
    rc = cli.main(["snapshot-scheduler", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and len(calls) == 1 and "snapshot-all" in calls[0][0]
    assert "код 0" in out and "матчей в окне: 1" in out
    # без матчей в окне — CLI тоже не дёргает API
    path2 = _db(tmp_path / "cli2.db", [("nba", 5, 1)], now=now)
    calls.clear()
    rc = cli.main(["snapshot-scheduler", "--db", path2])
    out = capsys.readouterr().out
    assert rc == 0 and calls == [] and "0 кредитов" in out


def test_snapshot_all_comma_sport_list(tmp_path, monkeypatch, capsys):
    """--sport nhl,nba — только NHL/NBA; неизвестный вид — rc 2."""
    import types
    from footy import hockey_journal as hj, basketball_journal as bj, journal
    calls = []

    class Svc:
        odds_provider = None

    monkeypatch.setattr("footy.hockey_service.HockeyService", Svc)
    monkeypatch.setattr("footy.basketball_service.BasketballService", Svc)
    monkeypatch.setattr(hj, "snapshot_all",
                        lambda svc, db, hours=36: calls.append("nhl") or 2)
    monkeypatch.setattr(bj, "snapshot_all",
                        lambda svc, db, hours=36: calls.append("nba") or 3)
    monkeypatch.setattr(journal, "record", lambda *a, **k: calls.append("football") or 4)
    monkeypatch.setattr(journal, "update_results", lambda *a, **k: 0)
    path = str(tmp_path / "cs.db")
    rc = cli.main(["snapshot-all", "--sport", "nhl,nba", "--window", "3", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and calls == ["nhl", "nba"] and "nhl=2, nba=3" in out
    rc = cli.main(["snapshot-all", "--sport", "tennis", "--db", path])
    assert rc == 2 and "неизвестный вид спорта" in capsys.readouterr().out
