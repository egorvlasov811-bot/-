"""Спека 24.12: pre-game probable starters (ESPN probableStartingGoalie) дают
имя вратаря ДО игры → goalie_status='projected' + goalie_source='pregame_source';
TBD → projected без имени ('pregame_tbd'). confirmed (post-game) не трогаем;
сеть в тестах не бьём (mock fetch)."""
import sqlite3
from datetime import datetime, timedelta, timezone

from footy import team_form

NOW = datetime.now(timezone.utc)
START = (NOW + timedelta(hours=2)).isoformat()


def _db(tmp_path):
    db = sqlite3.connect(str(tmp_path / "gp.db"))
    db.row_factory = sqlite3.Row
    db.executescript(team_form.SCHEMA)
    team_form._ensure_columns(db)
    for team in ("Florida Panthers", "Tampa Bay Lightning"):
        db.execute("INSERT INTO nhl_team_form (team, taken_at, goalie, goalie_status) "
                   "VALUES (?,?,NULL,'projected')", (team, NOW.isoformat()))
    db.commit()
    return db


def _entries():
    return [{"home": "Florida Panthers", "away": "Tampa Bay Lightning",
             "start": START, "game_id": 1}]


def _box_empty(gid):
    return {"home_goalie": None, "home_status": "projected",
            "away_goalie": None, "away_status": "projected"}


def test_pregame_name_sets_projected_with_source(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setattr("footy.data.nhl.fetch_nhl_goalie_pregame",
                        lambda day=None, get=None: {"FLA": "Jacob Markstrom",
                                                    "TBL": None})
    team_form.update_goalie_status(db, _entries(), now=NOW, fetch=_box_empty)
    fla = db.execute("SELECT goalie, goalie_status, goalie_source FROM nhl_team_form "
                     "WHERE team='Florida Panthers'").fetchone()
    assert fla["goalie"] == "Jacob Markstrom"
    assert fla["goalie_status"] == "projected"
    assert fla["goalie_source"] == "pregame_source"
    tbl = db.execute("SELECT goalie, goalie_source FROM nhl_team_form "
                     "WHERE team='Tampa Bay Lightning'").fetchone()
    assert tbl["goalie"] is None and tbl["goalie_source"] == "pregame_tbd"


def test_pregame_tbd_keeps_projected_without_name(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setattr("footy.data.nhl.fetch_nhl_goalie_pregame",
                        lambda day=None, get=None: {"FLA": None, "TBL": None})
    team_form.update_goalie_status(db, _entries(), now=NOW, fetch=_box_empty)
    for team in ("Florida Panthers", "Tampa Bay Lightning"):
        r = db.execute("SELECT goalie, goalie_status, goalie_source FROM nhl_team_form "
                       "WHERE team=?", (team,)).fetchone()
        assert r["goalie"] is None
        assert r["goalie_status"] == "projected"
        assert r["goalie_source"] == "pregame_tbd"
