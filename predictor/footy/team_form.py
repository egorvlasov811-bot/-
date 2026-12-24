"""Shadow-фичи формы команд NHL: броски, PDO, B2B, GSAx — только отображение.

shadow-фичи: отображение, не расчёт, до валидации CLV. Таблица nhl_team_form
пишется при снимке (hockey_journal.snapshot_all) и читается только
preliminary_picks для карточек; hockey_service.analyze()/value.py её не
видят — p_raw/EV/стейк не меняются.

Источники (бесплатные, кредиты The Odds API не тратятся):
  * броски/PDO — дневные сводки NHL Stats REST (data.nhl.NhlData, sog и счёт);
    прошлые дни лежат в дисковом кэше hist/nhl навсегда, поэтому сезонная
    агрегация при снимке обычно не делает новых запросов;
  * GSAx вратаря — MoneyPuck (data.moneypuck), кэш 12 ч;
  * travel_km — haversine между городами предыдущего и текущего матча по
    СТАТИЧЕСКОЙ офлайн-таблице CITY_COORDS (координат в проекте не было;
    добавлены публичные константы центров городов, геокодинг-API не
    используется, 0 внешних запросов). Нет предыдущего матча → NULL.
PDO команды = реализация бросков + отражения: GF/SF + (SA−GA)/SA.
xg/xga в разрешённых источниках кода нет — остаются NULL («нет данных»).
"""
from __future__ import annotations

import math
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

# shadow: до валидации CLV — центры городов арен NHL (офлайн-константы)
CITY_COORDS = {
    "ANA": (33.8366, -117.9143), "ARI": (33.4484, -112.0740),
    "BOS": (42.3601, -71.0589), "BUF": (42.8864, -78.8784),
    "CGY": (51.0447, -114.0719), "CAR": (35.7796, -78.6382),
    "CHI": (41.8781, -87.6298), "COL": (39.7392, -104.9903),
    "CBJ": (39.9612, -82.9988), "DAL": (32.7767, -96.7970),
    "DET": (42.3314, -83.0458), "EDM": (53.5461, -113.4938),
    "FLA": (26.1224, -80.1373), "LAK": (34.0522, -118.2437),
    "MIN": (44.9537, -93.0900), "MTL": (45.5017, -73.5673),
    "NSH": (36.1627, -86.7816), "NJD": (40.7357, -74.1724),
    "NYI": (40.7282, -73.5976), "NYR": (40.7128, -74.0060),
    "OTT": (45.4215, -75.6972), "PHI": (39.9526, -75.1652),
    "PIT": (40.4406, -79.9959), "SJS": (37.3382, -121.8863),
    "SEA": (47.6062, -122.3321), "STL": (38.6270, -90.1994),
    "TBL": (27.9506, -82.4572), "TOR": (43.6532, -79.3832),
    "UTA": (40.7608, -111.8910), "VAN": (49.2827, -123.1207),
    "VGK": (36.1699, -115.1398), "WSH": (38.9072, -77.0369),
    "WPG": (49.8951, -97.1384),
}
EARTH_R_KM = 6371.0


def haversine_km(a: tuple, b: tuple) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_R_KM * math.asin(math.sqrt(h))


def _travel_km(games, team: str, before: str, cur_abbr: Optional[str]) -> Optional[float]:
    """Расстояние город предыдущего сыгранного матча → город текущего.
    Город матча = город команды-хозяина того матча. Нет предыдущего → None."""
    prev_abbr = None
    for g in games:                      # games отсортированы по start
        if g.finished and g.start < before and team in (g.home, g.away):
            prev_abbr = g.home_abbr
    if not prev_abbr or not cur_abbr:
        return None
    a, b = CITY_COORDS.get(prev_abbr), CITY_COORDS.get(cur_abbr)
    if not a or not b:
        return None
    return round(haversine_km(a, b), 1)

SCHEMA = """
CREATE TABLE IF NOT EXISTS nhl_team_form (
  team TEXT, taken_at TEXT,
  shots_for REAL, shots_against REAL,
  xg REAL, xga REAL,
  pdo REAL, last5_shots REAL, last5_pdo REAL, last10_pdo REAL,
  b2b_flag INTEGER, travel_km REAL,
  gsax60 REAL, goalie TEXT,
  mp_goalie TEXT, goalie_disagree TEXT, ot_rate REAL,
  pdo_l5 REAL, gsax60_l5 REAL, ot_rate_l5 REAL,
  win_rate_l10 REAL, win_rate_l5 REAL, losing_streak INTEGER,
  winning_streak INTEGER,
  goalie_status TEXT DEFAULT 'unknown',
  goalie_source TEXT DEFAULT '',
  PRIMARY KEY (team, taken_at)
);
"""


def _ensure_columns(db: sqlite3.Connection) -> None:
    """Миграция уже созданной таблицы: новые shadow-колонки добавляются ALTER."""
    have = {r[1] for r in db.execute("PRAGMA table_info(nhl_team_form)")}
    for col in ("mp_goalie", "goalie_disagree"):
        if col not in have:
            db.execute(f"ALTER TABLE nhl_team_form ADD COLUMN {col} TEXT")
    if "ot_rate" not in have:
        db.execute("ALTER TABLE nhl_team_form ADD COLUMN ot_rate REAL")
    for col, typ in (("pdo_l5", "REAL"), ("gsax60_l5", "REAL"), ("ot_rate_l5", "REAL"),
                     ("win_rate_l10", "REAL"), ("win_rate_l5", "REAL"),
                     ("losing_streak", "INTEGER"), ("winning_streak", "INTEGER"),
                     ("goalie_source", "TEXT")):
        if col not in have:
            db.execute(f"ALTER TABLE nhl_team_form ADD COLUMN {col} {typ}")
    if "goalie_status" not in have:
        db.execute("ALTER TABLE nhl_team_form ADD COLUMN goalie_status TEXT "
                   "DEFAULT 'unknown'")


def ot_rates(db: sqlite3.Connection) -> dict:
    """Доля овертаймов команды за сезон (home+away) из nhl_results:
    COUNT(last_period IN ('OT','SO')) / COUNT(*). Только чтение БД, 0 API.
    Shadow: отображение, не расчёт EV/prob."""
    try:
        rows = db.execute(
            "SELECT s.home, s.away, r.last_period FROM nhl_results r "
            "JOIN (SELECT game_id, MAX(id) mid FROM nhl_snapshots GROUP BY game_id) x "
            "ON x.game_id = r.game_id JOIN nhl_snapshots s ON s.id = x.mid").fetchall()
    except sqlite3.OperationalError:
        return {}
    tot, ot = {}, {}
    for r in rows:
        for team in (r["home"], r["away"]):
            tot[team] = tot.get(team, 0) + 1
            if (r["last_period"] or "") in ("OT", "SO"):
                ot[team] = ot.get(team, 0) + 1
    return {t: ot.get(t, 0) / n for t, n in tot.items() if n}


def result_form(db: sqlite3.Connection) -> dict:
    """Форма по фактическим результатам (nhl_results, дедуп снимков MAX(id),
    порядок start DESC): win_rate L10/L5, ot_rate L5 и losing_streak (подряд
    идущие поражения). Только чтение БД, 0 API; shadow — не расчёт EV/prob.
    PDO/GSAx из nhl_results не считаются: там нет бросков, а MoneyPuck отдаёт
    GSAx только за сезон (gsax60_l5 остаётся NULL)."""
    try:
        rows = db.execute(
            "SELECT s.home, s.away, r.hg, r.ag, r.last_period FROM nhl_results r "
            "JOIN (SELECT game_id, MAX(id) mid FROM nhl_snapshots GROUP BY game_id) x "
            "ON x.game_id = r.game_id JOIN nhl_snapshots s ON s.id = x.mid "
            "ORDER BY s.start DESC").fetchall()
    except sqlite3.OperationalError:
        return {}
    games: Dict[str, list] = {}
    for r in rows:
        for team in (r["home"], r["away"]):
            gf, ga = (r["hg"], r["ag"]) if team == r["home"] else (r["ag"], r["hg"])
            games.setdefault(team, []).append(
                (gf > ga, (r["last_period"] or "") in ("OT", "SO")))
    out = {}
    for team, gs in games.items():
        w10, w5 = gs[:10], gs[:5]
        streak = 0
        for won, _ot in gs:
            if won:
                break
            streak += 1
        wstreak = 0
        for won, _ot in gs:
            if not won:
                break
            wstreak += 1
        out[team] = {
            "win_rate_l10": sum(w for w, _ in w10) / len(w10) if w10 else None,
            "win_rate_l5": sum(w for w, _ in w5) / len(w5) if w5 else None,
            "ot_rate_l5": sum(o for _, o in w5) / len(w5) if w5 else None,
            "losing_streak": streak, "winning_streak": wstreak}
    # освежаем последнюю строку формы команды между снимками (19.12):
    # fill пишет эти колонки при снимке, UPDATE закрывает окно между ними
    try:
        for team, data in out.items():
            db.execute(
                "UPDATE nhl_team_form SET win_rate_l10=?, win_rate_l5=?, "
                "losing_streak=?, winning_streak=? WHERE team=? AND taken_at="
                "(SELECT MAX(taken_at) FROM nhl_team_form WHERE team=?)",
                (data["win_rate_l10"], data["win_rate_l5"], data["losing_streak"],
                 data["winning_streak"], team, team))
        db.commit()
    except sqlite3.OperationalError:
        pass                      # таблицы формы ещё нет — обновлять нечего
    return out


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
    otr = ot_rates(db)   # доля OT/SO за сезон из nhl_results (shadow)
    rf = result_form(db)   # win-rate L10/L5, ot L5, losing streak (shadow)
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
            travel = _travel_km(games, team, e["start"], abbr.get(e["home"]))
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
            f = rf.get(team) or {}
            db.execute(
                "INSERT OR REPLACE INTO nhl_team_form (team, taken_at, shots_for, "
                "shots_against, xg, xga, pdo, last5_shots, last5_pdo, last10_pdo, "
                "b2b_flag, travel_km, gsax60, goalie, mp_goalie, goalie_disagree, "
                "ot_rate, pdo_l5, gsax60_l5, ot_rate_l5, win_rate_l10, win_rate_l5, "
                "losing_streak, winning_streak, goalie_status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (team, now.isoformat(), season["shots_for"], season["shots_against"],
                 None, None, season["pdo"], last5["shots_for"], last5["pdo"],
                 last10["pdo"], b2b, travel, gsax60, goalie, mp_goalie, dis,
                 otr.get(team), last5["pdo"], None, f.get("ot_rate_l5"),
                 f.get("win_rate_l10"), f.get("win_rate_l5"),
                 f.get("losing_streak"), f.get("winning_streak"),
                 "confirmed" if e.get("confirmed") else "projected"))
            n += 1
    db.commit()
    return n


GOALIE_WINDOW_H = 2.0


def apply_pregame_goalies(db: sqlite3.Connection, entries: List[dict],
                          now: Optional[datetime] = None, fetch=None) -> int:
    """Pre-game probable starters (ESPN, бесплатно) ДО boxscore-окна: знаем
    кто, но не подтверждён стартером → goalie_status='projected' +
    goalie_source='pregame_source'; endpoint дал TBD → 'pregame_tbd' без
    имени. confirmed не трогаем (post-game путь цел). Сеть упала → 0, не
    crash. Только отображение и projected-гейт; EV/prob не меняются."""
    from .data.nhl import fetch_nhl_goalie_pregame, NHL_TEAMS
    now = now or datetime.now(timezone.utc)
    fetch = fetch or fetch_nhl_goalie_pregame
    rev = {name: abbr for abbr, name in NHL_TEAMS.items()}
    days = sorted({(e.get("start") or "")[:10] for e in entries if e.get("start")})
    pre: dict = {}
    for d in days:
        try:
            pre.update(fetch(d) or {})
        except Exception:
            continue
    if not pre:
        return 0
    n = 0
    for e in entries:
        for side in ("home", "away"):
            team = e.get(side)
            abbr = rev.get(team)
            if not team or abbr is None or abbr not in pre:
                continue
            row = db.execute("SELECT goalie_status FROM nhl_team_form WHERE team=? "
                             "ORDER BY taken_at DESC LIMIT 1", (team,)).fetchone()
            if row is None or row["goalie_status"] == "confirmed":
                continue
            name = pre[abbr]
            if name:
                db.execute("UPDATE nhl_team_form SET goalie=?, "
                           "goalie_status='projected', goalie_source='pregame_source' "
                           "WHERE team=? AND taken_at=(SELECT MAX(taken_at) "
                           "FROM nhl_team_form WHERE team=?)", (name, team, team))
            else:
                db.execute("UPDATE nhl_team_form SET goalie_source='pregame_tbd' "
                           "WHERE team=? AND taken_at=(SELECT MAX(taken_at) "
                           "FROM nhl_team_form WHERE team=?)", (team, team))
            n += 1
    db.commit()
    return n


def update_goalie_status(db: sqlite3.Connection, entries: List[dict],
                         now: Optional[datetime] = None, fetch=None) -> int:
    """Официальный NHL boxscore за GOALIE_WINDOW_H часа до старта: стартер
    (starter=true) → goalie_status='confirmed' в последней строке команды;
    boxscore пуст → 'projected', запрос упал → 'unknown'. Вне окна запросов
    нет. Если официальный стартер отличается от DF-прогноза (фамилия), его
    имя замещает goalie — официальный состав авторитетнее прогноза сайта.
    Только отображение: EV/prob не меняются. Возвращает число строк.

    Предел источника: 'confirmed' физически невозможен ДО игры — boxscore
    публикуется только после начала; pre-game максимум = 'projected' с именем
    (ESPN probableStartingGoalie, apply_pregame_goalies вызывается ниже до
    boxscore-окна). Ночной снимок сам по себе confirmed не даёт — защита от
    переоценки projected-ног живёт в гейте vbank._goalie_gate."""
    from .data.nhl import fetch_nhl_goalie_status
    now = now or datetime.now(timezone.utc)
    db.executescript(SCHEMA)
    _ensure_columns(db)
    try:   # pre-game имя вратаря (ESPN) до boxscore-окна; сеть упала — пропуск
        apply_pregame_goalies(db, entries, now)
    except Exception:
        pass
    fetch = fetch or fetch_nhl_goalie_status
    cache: Dict[int, dict] = {}
    n = 0
    for e in entries:
        st = datetime.fromisoformat(e["start"].replace("Z", "+00:00"))
        if not st - timedelta(hours=GOALIE_WINDOW_H) <= now < st:
            continue
        gid = e.get("game_id")
        if gid is None:
            continue
        if gid not in cache:
            try:
                cache[gid] = fetch(gid)
            except Exception:
                cache[gid] = {"home_goalie": None, "home_status": "unknown",
                              "away_goalie": None, "away_status": "unknown"}
        js = cache[gid]
        for side in ("home", "away"):
            team = e[side]
            row = db.execute("SELECT goalie, goalie_source FROM nhl_team_form "
                             "WHERE team=? ORDER BY taken_at DESC LIMIT 1",
                             (team,)).fetchone()
            if row is None:
                continue
            status = js.get(f"{side}_status") or "unknown"
            name = js.get(f"{side}_goalie")
            goalie = row["goalie"]
            if status == "confirmed" and name:
                cur = (goalie or "").split()
                if not cur or cur[-1].lower() != name.split()[-1].lower():
                    goalie = name
            elif row["goalie_source"] == "pregame_source":
                status = "projected"   # пустой boxscore не затирает pregame-имя
            db.execute("UPDATE nhl_team_form SET goalie_status=?, goalie=? "
                       "WHERE team=? AND taken_at=(SELECT MAX(taken_at) "
                       "FROM nhl_team_form WHERE team=?)",
                       (status, goalie, team, team))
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


NBA_SCHEMA = """
CREATE TABLE IF NOT EXISTS nba_team_form (
  team TEXT NOT NULL, taken_at TEXT NOT NULL,
  b2b_flag INTEGER, win_rate_l10 REAL, win_rate_l5 REAL, losing_streak INTEGER,
  PRIMARY KEY (team, taken_at)
);
"""


def latest_nba(db: sqlite3.Connection, team: str, now: datetime) -> Optional[dict]:
    """Последняя shadow-строка NBA команды не позже now (только чтение).
    travel_km/goalie_status у NBA нет — источник не даёт перелёты/вратарей."""
    try:
        r = db.execute("SELECT * FROM nba_team_form WHERE team=? AND taken_at<=? "
                       "ORDER BY taken_at DESC LIMIT 1",
                       (team, now.isoformat())).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(r) if r else None


def season_win_rates(db: sqlite3.Connection, sport: str = "nhl") -> Dict[str, float]:
    """Winrate за весь сезон по всем сыгранным матчам (дедуп снимков MAX(id));
    только чтение, 0 API. Для form_trend периодных ног (сезон/L10/L5)."""
    s_t, r_t, gh, ga = (("nhl_snapshots", "nhl_results", "hg", "ag") if sport == "nhl"
                        else ("nba_snapshots", "nba_results", "hs", "as_"))
    try:
        rows = db.execute(
            f"SELECT s.home, s.away, r.{gh} AS gf, r.{ga} AS ga FROM {r_t} r "
            f"JOIN (SELECT game_id, MAX(id) mid FROM {s_t} GROUP BY game_id) x "
            f"ON x.game_id = r.game_id JOIN {s_t} s ON s.id = x.mid").fetchall()
    except sqlite3.Error:
        return {}
    tot: Dict[str, tuple] = {}
    for r in rows:
        for team, gf, ga_ in ((r["home"], r["gf"], r["ga"]),
                              (r["away"], r["ga"], r["gf"])):
            w, n = tot.get(team, (0, 0))
            tot[team] = (w + int(gf > ga_), n + 1)
    return {t: w / n for t, (w, n) in tot.items() if n}


def _nba_games(db: sqlite3.Connection) -> Dict[str, list]:
    """(won, start) сыгранных матчей команды, порядок start DESC; дедуп
    снимков MAX(id) — иначе один матч считается несколько раз."""
    try:
        rows = db.execute(
            "SELECT s.home, s.away, r.hs, r.as_, s.start FROM nba_results r "
            "JOIN (SELECT game_id, MAX(id) mid FROM nba_snapshots GROUP BY game_id) x "
            "ON x.game_id = r.game_id JOIN nba_snapshots s ON s.id = x.mid "
            "ORDER BY s.start DESC").fetchall()
    except sqlite3.OperationalError:
        return {}
    games: Dict[str, list] = {}
    for r in rows:
        for team in (r["home"], r["away"]):
            gf, ga = (r["hs"], r["as_"]) if team == r["home"] else (r["as_"], r["hs"])
            games.setdefault(team, []).append((gf > ga, r["start"]))
    return games


def _nba_form(gs: list) -> dict:
    w10, w5 = gs[:10], gs[:5]
    streak = 0
    for won, _start in gs:
        if won:
            break
        streak += 1
    return {"win_rate_l10": sum(w for w, _ in w10) / len(w10) if w10 else None,
            "win_rate_l5": sum(w for w, _ in w5) / len(w5) if w5 else None,
            "losing_streak": streak}


def nba_result_form(db: sqlite3.Connection) -> dict:
    """Форма NBA по фактическим результатам (0 API); освежает последнюю
    строку nba_team_form между снимками, как result_form для NHL."""
    games = _nba_games(db)
    out = {team: _nba_form(gs) for team, gs in games.items()}
    try:
        for team, d in out.items():
            db.execute("UPDATE nba_team_form SET win_rate_l10=?, win_rate_l5=?, "
                       "losing_streak=? WHERE team=? AND taken_at=(SELECT MAX(taken_at) "
                       "FROM nba_team_form WHERE team=?)",
                       (d["win_rate_l10"], d["win_rate_l5"], d["losing_streak"],
                        team, team))
        db.commit()
    except sqlite3.OperationalError:
        pass                      # таблицы формы ещё нет — обновлять нечего
    return out


def fill_nba_team_form(db: sqlite3.Connection, entries: Optional[List[dict]] = None,
                       now: Optional[datetime] = None) -> int:
    """Shadow-форма NBA для команд снимка: win_rate L10/L5, losing_streak и
    b2b (сыгранный матч за день до старта, как у NHL) из локальных
    nba_results+nba_snapshots — 0 API. entries: {home, away, start};
    по умолчанию — последние снимки матчей за последние 48 ч.
    Только отображение — не расчёт EV/prob."""
    now = now or datetime.now(timezone.utc)
    db.executescript(NBA_SCHEMA)
    if entries is None:
        entries = [dict(r) for r in db.execute(
            "SELECT s.home, s.away, s.start FROM nba_snapshots s JOIN "
            "(SELECT game_id, MAX(id) mid FROM nba_snapshots GROUP BY game_id) x "
            "ON x.mid = s.id WHERE s.start >= ?",
            ((now - timedelta(hours=48)).isoformat(),))]
    games = _nba_games(db)
    n = 0
    for e in entries:
        prev = (date.fromisoformat(e["start"][:10]) - timedelta(days=1)).isoformat()
        for side in ("home", "away"):
            team = e[side]
            gs = [g for g in games.get(team, []) if g[1] < e["start"]]
            f = _nba_form(gs)
            b2b = int(any(g[1][:10] == prev for g in gs))
            db.execute("INSERT OR REPLACE INTO nba_team_form (team, taken_at, "
                       "b2b_flag, win_rate_l10, win_rate_l5, losing_streak) "
                       "VALUES (?,?,?,?,?,?)",
                       (team, now.isoformat(), b2b, f["win_rate_l10"],
                        f["win_rate_l5"], f["losing_streak"]))
            n += 1
    db.commit()
    return n
