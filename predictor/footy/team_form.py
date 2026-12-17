"""Shadow-фичи формы команд NHL: броски, PDO, B2B, GSAx — только отображение.

shadow-фичи: отображение, не расчёт, до валидации CLV. Таблица nhl_team_form
пишется при снимке (hockey_journal.snapshot_all) и читается только
preliminary_picks для карточек; hockey_service.analyze()/value.py её не
видят — p_raw/EV/стейк не меняются.

Источники (бесплатные, кредиты The Odds API не тратятся):
  * броски/PDO — дневные сводки NHL Stats REST (data.nhl.NhlData, sog и счёт);
    прошлые дни лежат в дисковом кэше hist/nhl навсегда, поэтому сезонная
    агрегация при снимке обычно не делает новых запросов;
  * GSAx вратаря — MoneyPuck (data.moneypuck), кэш 12 ч.
PDO команды = реализация бросков + отражения: GF/SF + (SA−GA)/SA.
xg/xga и travel_km в разрешённых источниках кода нет — остаются NULL
(«нет данных»), не выдумываются.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS nhl_team_form (
  team TEXT, taken_at TEXT,
  shots_for REAL, shots_against REAL,
  xg REAL, xga REAL,
  pdo REAL, last5_shots REAL, last5_pdo REAL, last10_pdo REAL,
  b2b_flag INTEGER, travel_km REAL,
  gsax60 REAL, goalie TEXT,
  mp_goalie TEXT, goalie_disagree TEXT,
  PRIMARY KEY (team, taken_at)
);
"""


def _ensure_columns(db: sqlite3.Connection) -> None:
    """Миграция уже созданной таблицы: новые shadow-колонки добавляются ALTER."""
    have = {r[1] for r in db.execute("PRAGMA table_info(nhl_team_form)")}
    for col in ("mp_goalie", "goalie_disagree"):
        if col not in have:
            db.execute(f"ALTER TABLE nhl_team_form ADD COLUMN {col} TEXT")


def _season_start(d: date) -> date:
    return date(d.year if d.month >= 9 else d.year - 1, 10, 1)


def _team_rows(games, team: str, before: str) -> List[tuple]:
    """(sf, sa, gf, ga) сыгранных матчей команды до старта матча, по порядку."""
    out = []
    for g in games:
        if not g.finished or g.game_type not in (2, 3) or g.start >= before:
            continue
        if g.home_sog is None or g.away_sog is None:
            continue
        hg, ag = g.reg_goals
        if g.home == team:
            out.append((g.home_sog, g.away_sog, hg, ag))
        elif g.away == team:
            out.append((g.away_sog, g.home_sog, ag, hg))
    return out


def _agg(rows: List[tuple]) -> dict:
    if not rows:
        return {"shots_for": None, "shots_against": None, "pdo": None}
    sf = sum(r[0] for r in rows)
    sa = sum(r[1] for r in rows)
    gf = sum(r[2] for r in rows)
    ga = sum(r[3] for r in rows)
    return {"shots_for": sf / len(rows), "shots_against": sa / len(rows),
            "pdo": (gf / sf + (sa - ga) / sa) if sf and sa else None}


def fill(db: sqlite3.Connection, entries: List[dict],
         now: Optional[datetime] = None, nhl=None, moneypuck=None) -> int:
    """Дозаполняет nhl_team_form для команд матчей снимка. entries:
    {home, away, start, g_home, g_away}. Возвращает число записанных строк."""
    from .data.nhl import NhlData, NHL_TEAMS
    now = now or datetime.now(timezone.utc)
    db.executescript(SCHEMA)
    _ensure_columns(db)
    if not entries:
        return 0
    abbr = {name: ab for ab, name in NHL_TEAMS.items()}
    if nhl is None:
        nhl = NhlData()
    if moneypuck is None:
        from .data.moneypuck import MoneyPuck
        moneypuck = MoneyPuck() if os.environ.get("FOOTY_MONEYPUCK", "1") else False
    mp_season = None
    if moneypuck:
        from .data.moneypuck import season_of
        mp_season = season_of(now.date())
    starts = [e["start"] for e in entries]
    d0 = min(_season_start(datetime.fromisoformat(s.replace("Z", "+00:00")).date())
             for s in starts)
    d1 = max(max(datetime.fromisoformat(s.replace("Z", "+00:00")).date() for s in starts),
             now.date())
    games = sorted(nhl.range(d0, d1), key=lambda g: g.start)
    n = 0
    for e in entries:
        prev = (datetime.fromisoformat(e["start"].replace("Z", "+00:00")).date()
                - timedelta(days=1)).isoformat()
        for side in ("home", "away"):
            team = e[side]
            rows = _team_rows(games, team, e["start"])
            season, last5, last10 = _agg(rows), _agg(rows[-5:]), _agg(rows[-10:])
            b2b = int(any(g.date == prev and g.finished and
                          (g.home == team or g.away == team) for g in games))
            goalie = e.get(f"g_{side}")
            gsax60 = None
            if goalie and moneypuck:
                try:
                    x = moneypuck.goalie(goalie)
                    gsax60 = x.get("gsax60") if x else None
                except Exception:
                    gsax60 = None
            # страховка DailyFaceoff × MoneyPuck: только предупреждение, не подмена
            mp_goalie = dis = None
            if moneypuck and mp_season is not None and abbr.get(team):
                from .data.goalies import disagree, mp_starter
                mp_goalie = mp_starter(moneypuck, abbr[team], mp_season)
                try:
                    roster = [v for v in moneypuck.season(mp_season).values()
                              if v.get("team") == abbr[team]]
                except Exception:
                    roster = None
                dis = disagree(goalie, mp_goalie, confirmed=e.get("confirmed", 0),
                               roster=roster)
            db.execute(
                "INSERT OR REPLACE INTO nhl_team_form (team, taken_at, shots_for, "
                "shots_against, xg, xga, pdo, last5_shots, last5_pdo, last10_pdo, "
                "b2b_flag, travel_km, gsax60, goalie, mp_goalie, goalie_disagree) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (team, now.isoformat(), season["shots_for"], season["shots_against"],
                 None, None, season["pdo"], last5["shots_for"], last5["pdo"],
                 last10["pdo"], b2b, None, gsax60, goalie, mp_goalie, dis))
            n += 1
    db.commit()
    return n


def latest(db: sqlite3.Connection, team: str, now: datetime) -> Optional[dict]:
    """Последняя shadow-строка команды не позже now (только чтение)."""
    try:
        r = db.execute("SELECT * FROM nhl_team_form WHERE team=? AND taken_at<=? "
                       "ORDER BY taken_at DESC LIMIT 1",
                       (team, now.isoformat())).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(r) if r else None
