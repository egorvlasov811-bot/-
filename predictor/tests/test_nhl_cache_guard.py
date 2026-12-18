"""Кэш NHL-сводок: прошлый день, снятый ДО окончания матчей (PRE/FUT),
не кэшируется навечно — иначе update_results/settle навсегда теряют счёты.
Полный прошлый день — из кэша без запроса; свежий день — TTL 600 с."""
import json
import os
import time
from datetime import date, datetime, timezone

from footy.data.nhl import NhlData

TODAY = date(2026, 12, 18)


def _day_json(state):
    return {"games": [{"id": 7, "gameType": 2, "gameState": state,
                       "startTimeUTC": "2026-12-16T00:00:00Z",
                       "homeTeam": {"abbrev": "H", "placeName": {"default": "H"},
                                    "score": 4 if state in ("OFF", "FINAL") else None},
                       "awayTeam": {"abbrev": "A", "placeName": {"default": "A"},
                                    "score": 3 if state in ("OFF", "FINAL") else None}}]}


def _write_cache(tmp_path, d, state, age_sec):
    p = tmp_path / "nhl" / f"{d.isoformat()}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(_day_json(state)), encoding="utf-8")
    old = time.time() - age_sec
    os.utime(p, (old, old))
    return p


def test_incomplete_past_day_refetched(tmp_path):
    calls = []

    def get(url):
        calls.append(url)
        return _day_json("FINAL")

    _write_cache(tmp_path, date(2026, 12, 16), "PRE", age_sec=3 * 86400)
    data = NhlData(directory=str(tmp_path), get=get, pause=0,
                   today=lambda: TODAY)
    games = data.day(date(2026, 12, 16))
    assert calls and games[0].finished and games[0].hg == 4
    # после перечитки кэш полный — повторный вызов без запроса
    n = len(calls)
    assert data.day(date(2026, 12, 16))[0].finished
    assert len(calls) == n


def test_complete_past_day_served_from_cache(tmp_path):
    def get(url):
        raise AssertionError("полный прошлый день не должен перечитываться")

    _write_cache(tmp_path, date(2026, 12, 16), "FINAL", age_sec=3 * 86400)
    data = NhlData(directory=str(tmp_path), get=get, pause=0,
                   today=lambda: TODAY)
    assert data.day(date(2026, 12, 16))[0].hg == 4


def test_fresh_day_ttl_unchanged(tmp_path):
    calls = []

    def get(url):
        calls.append(url)
        return _day_json("PRE")

    _write_cache(tmp_path, TODAY, "PRE", age_sec=30)
    data = NhlData(directory=str(tmp_path), get=get, pause=0,
                   today=lambda: TODAY)
    assert not data.day(TODAY)[0].finished and not calls   # TTL 600 с не истёк
    _write_cache(tmp_path, TODAY, "PRE", age_sec=700)
    assert not data.day(TODAY)[0].finished and len(calls) == 1
