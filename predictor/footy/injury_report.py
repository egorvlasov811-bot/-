"""Авто-травмы NHL из бесплатного injury-report ESPN (без ключа, 0 кредитов).

Официальные endpoint'ы проверены живьём 2026-12-17: api.nhle.com/stats/rest/en/
injury-report и api-web.nhle.com/v1/injury-report — 404 (закрыты/переехали),
nhl.com/info/injury-report — 302 без JSON. Рабочий аналог, который реально
отдаёт список {team, player, status}: ESPN site.api.espn.com/.../nhl/injuries
(статусы Out / Injured Reserve / Day-To-Day; GDT маппится, если появится).

shadow: до валидации CLV — строки source='auto' НЕ входят в модель
(hockey_factors.star_out их игнорирует), только гейт-пометка ноги и UI.
Сбой источника не ломает снимок (try/except в hockey_journal.snapshot_all).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, List, Optional

URL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries"
STATUS = {"out": "out", "injured reserve": "ir", "ir": "ir",
          "day-to-day": "dtd", "game-time decision": "gdt", "questionable": "gdt"}


def _get(url: str) -> dict:
    import requests
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 footy"})
    r.raise_for_status()
    return r.json()


def fetch(get: Callable[[str], dict] = _get) -> List[dict]:
    """[{team, player, status, date}] из injury-report; неизвестные статусы
    пропускаются (не выдумываем)."""
    js = get(URL)
    out = []
    for t in js.get("injuries") or []:
        team = t.get("displayName")
        for i in t.get("injuries") or []:
            name = (i.get("athlete") or {}).get("displayName")
            st = STATUS.get((i.get("status") or "").strip().lower())
            if team and name and st:
                out.append({"team": team, "player": name, "status": st,
                            "date": i.get("date")})
    return out


def fill(db, entries: List[dict], now: Optional[datetime] = None,
         get: Callable[[str], dict] = _get,
         rows: Optional[List[dict]] = None) -> int:
    """Авто-травмы команд окна снимка → nhl_injuries (source='auto', game_id).
    Обновление по (game_id, player): авто-строки игры перезаписываются целиком
    (выздоровевшие исчезают). Ручные флаги (source NULL/manual) не трогаются и
    имеют приоритет над авто-строкой того же игрока."""
    from . import hockey_factors as hf
    now = now or datetime.now(timezone.utc)
    db = hf.connect(db)
    if rows is None:
        rows = fetch(get)
    games = {}
    for e in entries:
        for side in ("home", "away"):
            games[e[side]] = e["game_id"]
    for gid in set(games.values()):
        db.execute("DELETE FROM nhl_injuries WHERE game_id=? AND source='auto'",
                   (gid,))
    n, seen = 0, set()
    for r in rows:
        gid = games.get(r["team"])
        key = (gid, r["player"])
        if gid is None or key in seen:
            continue
        seen.add(key)
        ex = db.execute("SELECT source FROM nhl_injuries WHERE team=? AND player=?",
                        (r["team"], r["player"])).fetchone()
        if ex is not None and (ex["source"] or "manual") != "auto":
            continue                      # ручной флаг авторитетнее авто
        ts = db.execute("SELECT player FROM nhl_top_scorers WHERE team=?",
                        (r["team"],)).fetchone()
        if not (ts and ts["player"]):
            # флаг звезды: топ-1 бомбардир из бесплатного NHL club-stats (кэш 7 дней)
            from .data.nhl import NHL_TEAMS
            ab = next((a for a, n in NHL_TEAMS.items() if n == r["team"]), None)
            hf.top_scorer(db, r["team"], ab, now)
            ts = db.execute("SELECT player FROM nhl_top_scorers WHERE team=?",
                            (r["team"],)).fetchone()
        star = int(bool(ts and ts["player"] and
                        ts["player"].lower() == r["player"].lower()))
        db.execute("INSERT OR REPLACE INTO nhl_injuries (team, player, status, "
                   "is_star, updated_at, game_id, source, taken_at) "
                   "VALUES (?,?,?,?,?,?,?,?)",
                   (r["team"], r["player"], r["status"], star,
                    r.get("date") or now.isoformat(timespec="seconds"),
                    gid, "auto", now.isoformat(timespec="seconds")))
        n += 1
    db.commit()
    return n
