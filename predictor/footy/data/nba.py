"""NBA: результаты и линия DraftKings из открытого API ESPN.

Бесплатно, без ключа:
  * дневная сводка /scoreboard?dates=YYYYMMDD — счёт, статус, число периодов
    (> 4 — был овертайм), тип сезона (2 — регулярка, 3 — плей-офф);
  * линия букмекера (ESPN BET): core API .../events/ID/competitions/ID/odds —
    открытие и ЗАКРЫТИЕ по победе, форе и тоталу за прошлые сезоны; запасной
    вариант — блок pickcenter сводки матча (DraftKings, есть не для всех).
Прошедшие дни и линии сыгранных матчей кэшируются на диск навсегда.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, List, Optional

from . import history

BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
CORE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"


@dataclass
class NbaGame:
    id: int
    date: str            # yyyy-mm-dd (по UTC старта)
    start: str           # ISO UTC
    home: str            # «Orlando Magic»
    away: str
    home_abbr: str
    away_abbr: str
    state: str           # pre | in | post
    hs: Optional[int] = None
    as_: Optional[int] = None
    periods: int = 4
    season_type: int = 2  # 1 — предсезонка, 2 — регулярка, 3 — плей-офф, 5 — плей-ин

    @property
    def finished(self) -> bool:
        return self.state == "post" and self.hs is not None and self.as_ is not None


@dataclass
class PlayerLine:
    pid: str
    name: str
    minutes: float
    gmsc: float          # Game Score Холлинджера — вклад игрока за матч
    played: bool
    pts: float = 0.0     # очки за матч (для поправки на звёзд out)
    ast: float = 0.0     # передачи
    usg: float = 0.0     # usage proxy, % владениями команды (0 если не играл)


def _split(x: str) -> tuple:
    try:
        a, b = str(x).split("-")
        return float(a), float(b)
    except (ValueError, TypeError):
        return 0.0, 0.0


def game_score(st: dict) -> float:
    """PTS + 0.4·FG − 0.7·FGA − 0.4·(FTA − FT) + 0.7·ORB + 0.3·DRB + STL
    + 0.7·AST + 0.7·BLK − 0.4·PF − TOV."""
    f = lambda k: _num(st.get(k)) or 0.0
    fg, fga = _split(st.get("fieldGoalsMade-fieldGoalsAttempted"))
    ft, fta = _split(st.get("freeThrowsMade-freeThrowsAttempted"))
    return (f("points") + 0.4 * fg - 0.7 * fga - 0.4 * (fta - ft) + 0.7 * f("offensiveRebounds")
            + 0.3 * f("defensiveRebounds") + f("steals") + 0.7 * f("assists")
            + 0.7 * f("blocks") - 0.4 * f("fouls") - f("turnovers"))


def parse_boxscore(js: dict) -> dict:
    """{название команды: [PlayerLine]} из блока boxscore.players сводки."""
    out = {}
    for t in ((js.get("boxscore") or {}).get("players") or []):
        team = (t.get("team") or {}).get("displayName", "")
        rows = []
        for block in t.get("statistics") or []:
            keys = block.get("keys") or []
            for a in block.get("athletes") or []:
                st = dict(zip(keys, a.get("stats") or []))
                mins = _num(st.get("minutes")) or 0.0
                played = not a.get("didNotPlay") and mins > 0
                ath = a.get("athlete") or {}
                fg, fga = _split(st.get("fieldGoalsMade-fieldGoalsAttempted"))
                ft, fta = _split(st.get("freeThrowsMade-freeThrowsAttempted"))
                # usage proxy: доля владений игрока = FGA + 0.44·FTA + TOV
                poss = fga + 0.44 * fta + (_num(st.get("turnovers")) or 0.0)
                rows.append(PlayerLine(str(ath.get("id", "")), ath.get("displayName", ""),
                                       mins, game_score(st) if played else 0.0, played,
                                       _num(st.get("points")) or 0.0,
                                       _num(st.get("assists")) or 0.0, poss))
        # нормируем владения в долю команды по сыгравшим
        total = sum(r.usg for r in rows if r.played)
        if total > 0:
            for r in rows:
                if r.played:
                    r.usg = 100.0 * r.usg / total
        out[team] = rows
    return out


@dataclass
class NbaLine:
    ml_home: Optional[float] = None   # десятичные кэфы
    ml_away: Optional[float] = None
    spread: Optional[float] = None    # фора хозяев (−5.5 — хозяева фавориты)
    total: Optional[float] = None
    provider: str = ""


def american_to_decimal(x) -> Optional[float]:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if x == 0:
        return None
    return 1 + (x / 100 if x > 0 else 100 / -x)


def _int(x) -> Optional[int]:
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def parse_scoreboard(js: dict) -> List[NbaGame]:
    out = []
    for ev in js.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        teams = {t.get("homeAway"): t for t in comp.get("competitors", [])}
        h, a = teams.get("home") or {}, teams.get("away") or {}
        st = (comp.get("status") or ev.get("status") or {})
        start = ev.get("date", "")
        if start.endswith("Z") and len(start) == 17:   # 2026-01-15T19:00Z
            start = start[:-1] + ":00Z"
        out.append(NbaGame(
            id=_int(ev.get("id")) or 0, date=start[:10], start=start,
            home=(h.get("team") or {}).get("displayName", ""),
            away=(a.get("team") or {}).get("displayName", ""),
            home_abbr=(h.get("team") or {}).get("abbreviation", ""),
            away_abbr=(a.get("team") or {}).get("abbreviation", ""),
            state=((st.get("type") or {}).get("state") or ""),
            hs=_int(h.get("score")), as_=_int(a.get("score")),
            periods=_int(st.get("period")) or 4,
            season_type=_int((ev.get("season") or {}).get("type")) or 2))
    return out


def parse_quarters(js: dict) -> Optional[dict]:
    """Очки по четвертям из summary: header.competitions[0].competitors[]
    .linescores[0..3].displayValue (Q1..Q4). Нет linescores/неполные → None."""
    comp = ((js.get("header") or {}).get("competitions") or [{}])[0]
    out: dict = {}
    for c in comp.get("competitors") or []:
        side = c.get("homeAway")
        if side not in ("home", "away"):
            continue
        ls = c.get("linescores") or []
        suf = "h" if side == "home" else "a"
        for i in range(4):
            out[f"p{i + 1}_{suf}"] = _int(ls[i].get("displayValue")) if i < len(ls) else None
    if len(out) != 8 or any(v is None for v in out.values()):
        return None
    return out


def fetch_nba_quarters(game_id, get: Optional[Callable[[str], dict]] = None) -> Optional[dict]:
    """Четверти сыгранного матча NBA из ESPN summary (бесплатно, без ключа).
    Кэш на диск навсегда; ESPN не вернул linescores → None (не crash)."""
    path = os.path.join(history.DEFAULT_DIR, "nba", "quarters", f"{game_id}.json")
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f) or None
        except (OSError, ValueError):
            return None
    try:
        js = (get or _get)(f"{BASE}/summary?event={game_id}")
    except Exception:
        return None
    q = parse_quarters(js)
    if q:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(q, f)
        except OSError:
            pass
    return q


fetch_nba_boxscore = fetch_nba_quarters   # прежнее имя (совместимость)


def parse_pickcenter(js: dict) -> Optional[NbaLine]:
    pcs = js.get("pickcenter") or []
    if not pcs:
        return None
    pcs = sorted(pcs, key=lambda p: (p.get("provider") or {}).get("priority", 99))
    p = pcs[0]
    return NbaLine(
        ml_home=american_to_decimal((p.get("homeTeamOdds") or {}).get("moneyLine")),
        ml_away=american_to_decimal((p.get("awayTeamOdds") or {}).get("moneyLine")),
        spread=p.get("spread"), total=p.get("overUnder"),
        provider=(p.get("provider") or {}).get("name", ""))


def _num(x) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _price(side: dict, key: str = "moneyLine") -> Optional[float]:
    """Десятичный кэф: закрытие, иначе текущий, иначе верхнее поле (американский)."""
    for block in ("close", "current"):
        v = ((side.get(block) or {}).get(key) or {})
        if v.get("decimal"):
            return float(v["decimal"])
        if v.get("american"):
            return american_to_decimal(v["american"])
    return american_to_decimal(side.get(key)) if key == "moneyLine" else None


def parse_core_odds(js: dict) -> Optional[NbaLine]:
    """Предматчевая линия (не «Live Odds») из core API, закрытие в приоритете."""
    items = [it for it in js.get("items") or []
             if "live" not in ((it.get("provider") or {}).get("name") or "").lower()]
    if not items:
        return None
    it = items[0]
    h, a = it.get("homeTeamOdds") or {}, it.get("awayTeamOdds") or {}
    spread = _num((((h.get("close") or {}).get("pointSpread")) or {}).get("american"))
    if spread is None:
        spread = _num(it.get("spread"))
    total = _num((((it.get("close") or {}).get("total")) or {}).get("american"))
    if total is None:
        total = _num(it.get("overUnder"))
    return NbaLine(ml_home=_price(h), ml_away=_price(a), spread=spread, total=total,
                   provider=(it.get("provider") or {}).get("name", ""))


def _get(url: str) -> dict:
    import requests
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.json()


class NbaData:
    def __init__(self, directory: str = history.DEFAULT_DIR,
                 get: Callable[[str], dict] = _get, pause: float = 0.1,
                 today: Callable[[], date] = lambda: datetime.now(timezone.utc).date()):
        self.dir = os.path.join(directory, "nba")
        self.get = get
        self.pause = pause
        self.today = today

    def _cached(self, path: str, fresh: bool, url: str, extract=lambda x: x) -> dict:
        if os.path.isfile(path) and (not fresh or time.time() - os.path.getmtime(path) < 600):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        try:
            data = extract(self.get(url))
        except Exception:
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
            raise
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        if self.pause:
            time.sleep(self.pause)
        return data

    def day(self, d: date) -> List[NbaGame]:
        """Матчи дня (дата ESPN — по восточному времени)."""
        fresh = d >= self.today() - timedelta(days=1)
        js = self._cached(os.path.join(self.dir, "days", f"{d.isoformat()}.json"), fresh,
                          f"{BASE}/scoreboard?dates={d.strftime('%Y%m%d')}",
                          # храним только нужное: сводка с медиа весит сотни КБ
                          lambda js: {"events": [{
                              "id": e.get("id"), "date": e.get("date"),
                              "season": e.get("season"),
                              "competitions": [{
                                  "status": (e.get("competitions") or [{}])[0].get("status"),
                                  "competitors": [{
                                      "homeAway": t.get("homeAway"), "score": t.get("score"),
                                      "team": {k: (t.get("team") or {}).get(k)
                                               for k in ("displayName", "abbreviation")}}
                                      for t in (e.get("competitions") or [{}])[0]
                                      .get("competitors", [])]}]}
                              for e in js.get("events", [])]})
        return parse_scoreboard(js)

    def line(self, g: NbaGame) -> Optional[NbaLine]:
        """Линия ESPN BET (для сыгранных — закрытие, кэш навсегда); запасной
        вариант — DraftKings из сводки матча."""
        js = self._cached(os.path.join(self.dir, "odds", f"{g.id}.json"), not g.finished,
                          f"{CORE}/events/{g.id}/competitions/{g.id}/odds",
                          lambda js: {"items": [
                              {k: it.get(k) for k in ("provider", "spread", "overUnder",
                                                      "homeTeamOdds", "awayTeamOdds", "close")}
                              for it in (js.get("items") or [])]})
        ln = parse_core_odds(js)
        if ln is not None and ln.ml_home and ln.ml_away:
            return ln
        js = self._cached(os.path.join(self.dir, "lines", f"{g.id}.json"), not g.finished,
                          f"{BASE}/summary?event={g.id}",
                          lambda js: {"pickcenter": [
                              {k: p.get(k) for k in ("provider", "spread", "overUnder",
                                                     "homeTeamOdds", "awayTeamOdds")}
                              for p in (js.get("pickcenter") or [])]})
        return parse_pickcenter(js) or ln

    def boxscore(self, g: NbaGame) -> dict:
        """Протокол сыгранного матча: кто играл, минуты, Game Score."""
        def compact(js):
            return {"boxscore": {"players": [{
                "team": {"displayName": (t.get("team") or {}).get("displayName")},
                "statistics": [{"keys": b.get("keys"), "athletes": [{
                    "athlete": {k: (a.get("athlete") or {}).get(k) for k in ("id", "displayName")},
                    "didNotPlay": a.get("didNotPlay"), "stats": a.get("stats")}
                    for a in b.get("athletes") or []]} for b in t.get("statistics") or []]}
                for t in ((js.get("boxscore") or {}).get("players") or [])]}}
        js = self._cached(os.path.join(self.dir, "box", f"{g.id}.json"), not g.finished,
                          f"{BASE}/summary?event={g.id}", compact)
        return parse_boxscore(js)

    def range(self, d0: date, d1: date) -> List[NbaGame]:
        out, d = [], d0
        while d <= d1:
            out.extend(self.day(d))
            d += timedelta(days=1)
        return out

    def season(self, start_year: int) -> List[NbaGame]:
        """Сыгранные матчи регулярки, плей-ин и плей-офф сезона start_year/+1."""
        d1 = min(date(start_year + 1, 6, 30), self.today() - timedelta(days=1))
        games = self.range(date(start_year, 10, 1), d1)
        seen, out = set(), []
        for g in games:
            if g.finished and g.season_type in (2, 3, 5) and g.id not in seen:
                seen.add(g.id)
                out.append(g)
        out.sort(key=lambda g: g.start)
        return out

    def history(self, seasons_back: int = 3) -> List[NbaGame]:
        t = self.today()
        cur = t.year if t.month >= 9 else t.year - 1
        out = []
        for y in range(cur - seasons_back, cur + 1):
            out.extend(self.season(y))
        return out

    def upcoming(self, days: int = 2) -> List[NbaGame]:
        t = self.today()
        games = self.range(t - timedelta(days=1), t + timedelta(days=days))
        now = datetime.now(timezone.utc).isoformat()
        return sorted([g for g in games if g.start > now and g.season_type in (2, 3, 5)],
                      key=lambda g: g.start)
