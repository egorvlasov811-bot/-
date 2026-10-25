"""Подтверждённые составы (API-Football) и кто из основы не вышел в старт.

Бесплатный тариф API-Football не даёт текущий сезон по лигам/командам, но
отдаёт список всех матчей на дату (/fixtures?date=) и составы по id матча
(/fixtures/lineups) — этого хватает. Составы появляются за ~час до начала.
Лимит 100 запросов в сутки: день — 1 запрос (кэш 6 ч), состав — 1 запрос на
матч (готовый кэшируется навсегда, пустой — 10 минут).

«Основа» — из Understat (топ-5 лиг, бесплатно): кто выходил в старте хотя
бы в 3 из 5 последних матчей лиги (составы матчей — по id, без путаницы с
трансферами); вклад в атаку — доля в xG+xA команды за эти матчи.
Поправка к атаке модели — та же эвристика, что и у травм FPL:
  атака × (1 − REPLACEMENT · Σ доля невышедших), не ниже FLOOR.
"""

from __future__ import annotations

import json
import os
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable, Dict, List, Optional

from .. import teams as tm
from . import history, understat

API = "https://v3.football.api-sports.io"
DIR = os.path.join(history.DEFAULT_DIR, "lineups")
DAY_TTL = 6 * 3600
EMPTY_TTL = 600
LAST_MATCHES = 5          # основа — по стольким последним матчам в лиге
MIN_STARTS = 3            # из них в старте хотя бы столько
DAILY_BUDGET = 90          # из 100 бесплатных — запас на ручные запросы
REGULARS = 11
REPLACEMENT = 0.5
FLOOR = 0.8
ROTATION_COUNT = 3         # столько основных вне старта — это ротация
ROTATION_SHARE = 0.3       # или столько атаки


@dataclass
class Regular:
    name: str
    minutes: int
    share: float           # доля в xG+xA команды


@dataclass
class SideLineup:
    team: str
    xi: List[str]
    known: bool = False                       # есть ли «основа» для сравнения
    missing: List[Regular] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)   # откуда состав и основа
    notes: List[str] = field(default_factory=list)     # расхождения источников

    @property
    def missing_share(self) -> float:
        return sum(r.share for r in self.missing)

    @property
    def rotation(self) -> bool:
        return len(self.missing) >= ROTATION_COUNT or self.missing_share >= ROTATION_SHARE

    def attack_multiplier(self) -> float:
        return max(FLOOR, 1.0 - REPLACEMENT * self.missing_share)

    def to_dict(self) -> dict:
        return {"team": self.team, "xi": self.xi, "known": self.known,
                "rotation": self.rotation, "sources": self.sources, "notes": self.notes,
                "missing": [{"name": r.name, "share": round(r.share, 3)}
                            for r in self.missing]}


# ------------------------------------------------------------------ имена
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower().replace("-", " ").replace("'", "").strip()


def _tokens(name: str) -> List[str]:
    """Значимые части имени: без инициалов («K.»)."""
    return [t for t in _norm(name).replace(".", ". ").split()
            if not t.endswith(".") and len(t) > 2]


def same_player(api_name: str, full_name: str) -> bool:
    """«K. Kvaratskhelia» ~ «Khvicha Kvaratskhelia»; при сомнении — да
    (лучше не заметить замену, чем поднять ложную тревогу)."""
    a, b = _tokens(api_name), set(_tokens(full_name))
    if "." not in api_name and len(a) >= 2 and len(b) >= 2:
        # оба имени полные (ESPN ↔ ESPN/Understat): сверяем фамилию, а не любое слово —
        # иначе «Jan Bakker» совпал бы с «Jan Dijkstra»
        return a[-1] in b
    return bool(a) and any(t in b for t in a)


def compare(xi: List[str], regulars: List[Regular]) -> List[Regular]:
    return [r for r in regulars if not any(same_player(n, r.name) for n in xi)]


SOLO_SHARE = 0.10      # основной только по одному источнику — учитываем, если заметен в атаке


def merge_regulars(understat: List[Regular], espn: List[Regular]) -> List[Regular]:
    """Основа из двух источников: оба согласны — точно основной; только один —
    берём, если вклад в атаку от SOLO_SHARE. Доля — xG Understat, иначе ESPN."""
    if not understat or not espn:
        return list(understat or espn or [])
    out, used = [], set()
    for u in understat:
        e = next((x for x in espn if same_player(x.name, u.name) or same_player(u.name, x.name)), None)
        if e is not None:
            used.add(e.name)
            out.append(u)
        elif u.share >= SOLO_SHARE:
            out.append(u)
    out += [e for e in espn if e.name not in used and e.share >= SOLO_SHARE]
    tot = sum(r.share for r in out) or 1.0
    return [Regular(r.name, r.minutes, r.share / tot) for r in out]


def merge_side(api: Optional[SideLineup], espn: Optional[SideLineup],
               regs: List[Regular]) -> Optional[SideLineup]:
    """Один состав из двух: не в старте = нет ни в одном XI; расхождения — в notes."""
    if api is None and espn is None:
        return None
    base = espn or api
    side = SideLineup(base.team, list(base.xi))
    side.sources = [n for n, x in (("API-Football", api), ("ESPN", espn)) if x is not None]
    if api is not None and espn is not None:
        only_api = [n for n in api.xi if not any(same_player(n, m) or same_player(m, n) for m in espn.xi)]
        only_espn = [m for m in espn.xi if not any(same_player(n, m) or same_player(m, n) for n in api.xi)]
        if only_api or only_espn:
            side.notes.append("источники расходятся: "
                              + (f"только API — {', '.join(only_api[:3])}" if only_api else "")
                              + ("; " if only_api and only_espn else "")
                              + (f"только ESPN — {', '.join(only_espn[:3])}" if only_espn else ""))
    if regs:
        side.known = True
        both = list(api.xi if api else []) + list(espn.xi if espn else [])
        side.missing = compare(both, regs)
    return side


# ------------------------------------------------------------------ основа
def regulars_from_rosters(rosters: List[List[dict]], n: int = REGULARS,
                          min_starts: int = MIN_STARTS) -> List[Regular]:
    """Основа по последним матчам: кто чаще выходил в старте (затем минуты).

    rosters — составы команды по матчам (строки Understat getMatchData).
    """
    starts: Dict[str, int] = {}
    minutes: Dict[str, int] = {}
    xgi: Dict[str, float] = {}
    for roster in rosters:
        for r in roster:
            name = r.get("player", "")
            minutes[name] = minutes.get(name, 0) + int(r.get("time") or 0)
            xgi[name] = xgi.get(name, 0.0) + float(r.get("xG") or 0) + float(r.get("xA") or 0)
            if r.get("position") != "Sub":
                starts[name] = starts.get(name, 0) + 1
    total = sum(xgi.values()) or 1.0
    names = sorted((x for x in starts if starts[x] >= min_starts),
                   key=lambda x: (-starts[x], -minutes[x]))[:n]
    return [Regular(x, minutes[x], xgi[x] / total) for x in names]


def _match_get(url: str, referer: str) -> bytes:
    return understat._get(url, referer)


class PlayerBook:
    """Основа команд топ-5 лиг по последним LAST_MATCHES матчам (Understat).

    Матчи — из уже скачанных сезонов understat (hist/understat_<лига>_<год>),
    составы матчей кэшируются навсегда (hist/understat_match/<id>.json).
    """

    def __init__(self, directory: str = history.DEFAULT_DIR,
                 get: Callable[[str, str], bytes] = _match_get,
                 today: Optional[date] = None, last: int = LAST_MATCHES):
        self.directory = directory
        self.get = get
        self.today = today
        self.last = last
        self._matches: Optional[List[dict]] = None

    @property
    def matches(self) -> List[dict]:
        if self._matches is None:
            year = history.current_season_start(self.today)
            out = []
            for code in understat.LEAGUES:
                path = understat.season_path(code, year, self.directory)
                if not os.path.isfile(path):
                    try:
                        understat.download(code, [year], self.directory, today=self.today)
                    except Exception:
                        continue
                try:
                    with open(path, encoding="utf-8") as f:
                        out += [m for m in json.load(f) if m.get("isResult")]
                except (OSError, ValueError):
                    continue
            out.sort(key=lambda m: m.get("datetime", ""))
            self._matches = out
        return self._matches

    def _roster(self, match_id: str, side: str) -> List[dict]:
        d = os.path.join(self.directory, "understat_match")
        path = os.path.join(d, f"{match_id}.json")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                rosters = json.load(f)
        else:
            raw = json.loads(self.get(f"https://understat.com/getMatchData/{match_id}",
                                      f"https://understat.com/match/{match_id}"))
            rosters = raw.get("rosters") or {}
            os.makedirs(d, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(rosters, f)
        return list((rosters.get(side) or {}).values())

    def regulars(self, team: str) -> List[Regular]:
        titles = {m[s]["title"] for m in self.matches for s in ("h", "a")}
        key = tm.best_match(team, titles)
        if not key:
            return []
        played = [m for m in self.matches if key in (m["h"]["title"], m["a"]["title"])]
        rosters = []
        for m in played[-self.last:]:
            try:
                rosters.append(self._roster(m["id"], "h" if m["h"]["title"] == key else "a"))
            except Exception:
                continue
        return regulars_from_rosters(rosters) if rosters else []


# ------------------------------------------------------------------ составы
def _default_get(url: str, headers: dict, params: dict) -> dict:
    import requests
    r = requests.get(url, headers=headers, params=params, timeout=20)
    r.raise_for_status()
    return r.json()


class LineupSource:
    def __init__(self, key: Optional[str] = None, directory: str = DIR,
                 get: Callable[[str, dict, dict], dict] = _default_get,
                 clock: Callable[[], float] = time.time,
                 players: Optional[PlayerBook] = None):
        self.key = key if key is not None else os.environ.get("API_FOOTBALL_KEY", "")
        self.directory = directory
        self.get = get
        self.clock = clock
        self.players = players or PlayerBook()
        self._empty: Dict[int, float] = {}

    # учёт суточного лимита — в файле, общий для бота, веба и алертов
    def _budget_ok(self) -> bool:
        day = datetime.fromtimestamp(self.clock(), timezone.utc).date().isoformat()
        path = os.path.join(self.directory, "usage.json")
        try:
            with open(path) as f:
                u = json.load(f)
        except (OSError, ValueError):
            u = {}
        n = u.get(day, 0)
        if n >= DAILY_BUDGET:
            return False
        os.makedirs(self.directory, exist_ok=True)
        with open(path, "w") as f:
            json.dump({day: n + 1}, f)
        return True

    def _api(self, path: str, params: dict) -> Optional[dict]:
        if not self.key or not self._budget_ok():
            return None
        data = self.get(API + path, {"x-apisports-key": self.key}, params)
        if data.get("errors"):
            return None
        return data

    def fixtures_on(self, day: str) -> List[dict]:
        path = os.path.join(self.directory, f"day_{day}.json")
        if os.path.isfile(path) and self.clock() - os.path.getmtime(path) < DAY_TTL:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        data = self._api("/fixtures", {"date": day})
        if data is None:
            return []
        out = [{"id": x["fixture"]["id"], "utc": x["fixture"]["date"],
                "home": x["teams"]["home"]["name"], "home_id": x["teams"]["home"]["id"],
                "away": x["teams"]["away"]["name"]}
               for x in data.get("response", [])]
        os.makedirs(self.directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f)
        return out

    def find(self, home: str, away: str, kickoff_utc: str) -> Optional[dict]:
        day = kickoff_utc[:10]
        pairs = {(f["home"], f["away"]): f for f in self.fixtures_on(day)}
        return tm.match_pair(home, away, pairs)  # type: ignore[return-value]

    def lineup(self, fixture: dict) -> Optional[Dict[str, SideLineup]]:
        fid = fixture["id"]
        path = os.path.join(self.directory, f"lineup_{fid}.json")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                resp = json.load(f)
        else:
            if self.clock() - self._empty.get(fid, -1e12) < EMPTY_TTL:
                return None
            data = self._api("/fixtures/lineups", {"fixture": fid})
            resp = (data or {}).get("response") or []
            if len(resp) != 2:
                self._empty[fid] = self.clock()
                return None
            os.makedirs(self.directory, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(resp, f)
        out = {}
        for t in resp:
            side = "home" if t["team"]["id"] == fixture["home_id"] else "away"
            out[side] = SideLineup(t["team"]["name"],
                                   [p["player"]["name"] for p in t.get("startXI") or []])
        return out if len(out) == 2 else None

    def for_match(self, home: str, away: str, kickoff_utc: str) -> Optional[Dict[str, SideLineup]]:
        """Составы с отметкой, кто из основы не в старте; None — ещё нет.
        API-Football + основа Understat (топ-5); чего нет — из ESPN (любая его лига)."""
        try:
            fx = self.find(home, away, kickoff_utc)
            api = self.lineup(fx) if fx is not None else None
        except Exception:
            api = None
        esp, eregs = None, {}
        if self.espn is not None:            # ESPN — всегда: второй состав и вторая «основа»
            try:
                esp = self.espn.lineup(home, away, kickoff_utc)
                eregs = self.espn.regulars_for(home, away, kickoff_utc)
            except Exception:
                esp, eregs = None, {}
        if api is None and esp is None:
            return None
        out = {}
        for side, name in (("home", home), ("away", away)):
            try:
                ureg = self.players.regulars(name)
            except Exception:
                ureg = []
            regs = merge_regulars(ureg, eregs.get(side) or [])
            m = merge_side((api or {}).get(side), (esp or {}).get(side), regs)
            if m is not None:
                if ureg:
                    m.sources.append("основа: Understat" + (" + ESPN" if eregs.get(side) else ""))
                elif eregs.get(side):
                    m.sources.append("основа: ESPN")
                out[side] = m
        return out if len(out) == 2 else None

    @property
    def espn(self):
        if not hasattr(self, "_espn"):
            self._espn = None
            if os.environ.get("FOOTY_ESPN_LINEUPS", "1"):
                from .espn_lineups import EspnLineups
                self._espn = EspnLineups()
        return self._espn


