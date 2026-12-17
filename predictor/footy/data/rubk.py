"""Линии российских контор (Пари, Фонбет) — без входа и без кредитов.

Обе работают на одной платформе: список серверов линии — в <сайт>/urls.json,
вся предматчевая линия — GET <сервер>/events/list?lang=ru&version=0&
scopeMarket=<код> (Пари 2300, Фонбет 1600; gzip ~1.3 МБ). Исходы — числовые
коды (factor id), разобраны сверкой с приложением 20.10.2026 (Пари: «ОЗ
Фенербахче — Славия» 1.57, «ж/к ТБ 2.5 Ливерпуль — Вильярреал» 1.38).

Это не официальный API: формат может поменяться — тогда модуль молча вернёт
пусто, а бот покажет только «брать от». Запрос раз в RU_TTL секунд на контору.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

BOOKS = {
    "pari": {"name": "Пари", "site": "https://pari.ru", "scope": 2300},
    "fonbet": {"name": "Фонбет", "site": "https://fon.bet", "scope": 1600},
    "marathon": {"name": "Марафон", "site": "https://www.marathonbet.ru"},
}
# Марафон: своя линия (у Пари и Фонбета она одинаковая). Страница турнира ->
# матч (англ. названия в адресе) -> страница матча с data-selection-key.
MARATHON_LEAGUES = {
    "CL": "Football/Clubs.+International/UEFA+Champions+League",
    "EL": "Football/Clubs.+International/UEFA+Europa+League",
    "ECL": "Football/Clubs.+International/UEFA+Conference+League",
    "PL": "Football/England/Premier+League", "ELC": "Football/England/Championship",
    "PD": "Football/Spain/Primera+Division", "BL1": "Football/Germany/Bundesliga",
    "SA": "Football/Italy/Serie+A", "FL1": "Football/France/Ligue+1",
    "DED": "Football/Netherlands/Eredivisie", "PPL": "Football/Portugal/Primeira+Liga",
}

# коды исходов (одинаковы у Пари и Фонбета)
F_1X2 = {921: "home", 922: "draw", 923: "away"}
F_DC = {924: "1X", 1571: "12", 925: "X2"}
F_BTTS = {4241: "yes", 4242: "no"}
# (больше, меньше) — линия в поле pt
TOTALS = [(930, 931), (1696, 1697), (1727, 1728), (1730, 1731), (1733, 1734),
          (1736, 1737), (1739, 1791), (1793, 1794), (1796, 1797), (1799, 1800),
          (1802, 1803), (1805, 1806)]
TEAM1 = [(1809, 1810), (1812, 1813), (1815, 1816), (1818, 1819), (1821, 1822),
         (1824, 1825), (1827, 1828), (1830, 1831)]
TEAM2 = [(1854, 1871), (1873, 1874), (1880, 1881), (1883, 1884), (1886, 1887),
         (1893, 1894), (1896, 1897), (1899, 1900)]
SUB_KINDS = {400100: "corners", 400200: "cards"}
FOOTBALL = 1
HOCKEY, BASKETBALL = 2, 3
# НХЛ/НБА (сверено с The Odds API 23.10.2026). В хоккее у Пари исход, тоталы и
# форы — ОСНОВНОЕ время; победа с ОТ и буллитами — отдельно (7035/7036).
F_ML = {HOCKEY: (7035, 7036), BASKETBALL: (921, 923)}
# форы: (Ф1 с линией pt, Ф2 со своей линией pt)
HANDICAPS = [(910, 912), (927, 928), (989, 991), (1569, 1572), (1672, 1675), (1677, 1678),
             (1680, 1681), (1683, 1684), (1686, 1687), (1689, 1690), (1692, 1718)]
US_LEAGUE = {HOCKEY: "НХЛ", BASKETBALL: "НБА"}


def _get(url: str) -> bytes:
    import requests
    r = requests.get(url, timeout=40, headers={"User-Agent": "Mozilla/5.0",
                                               "Accept-Encoding": "gzip"})
    r.raise_for_status()
    return r.content


def _line(pt) -> Optional[str]:
    try:
        x = float(pt)
    except (TypeError, ValueError):
        return None
    return f"{x:g}"


def _pairs(fs: Dict[int, dict], pairs) -> Dict[str, dict]:
    out = {}
    for o, u in pairs:
        if o in fs and u in fs:
            ln = _line(fs[o].get("pt"))
            if ln:
                out[ln] = {"over": fs[o]["v"], "under": fs[u]["v"]}
    return out


def parse_factors(factors: List[dict]) -> dict:
    """Кэфы одного события (матч или его «угловые»/«желтые карты»)."""
    fs = {f["f"]: f for f in factors if f.get("v")}
    out: dict = {}
    x = {k: fs[f]["v"] for f, k in F_1X2.items() if f in fs}
    if len(x) == 3:
        out["1x2"] = x
    x = {k: fs[f]["v"] for f, k in F_DC.items() if f in fs}
    if x:
        out["dc"] = x
    x = {k: fs[f]["v"] for f, k in F_BTTS.items() if f in fs}
    if len(x) == 2:
        out["btts"] = x
    for key, pairs in (("totals", TOTALS), ("team1", TEAM1), ("team2", TEAM2)):
        x = _pairs(fs, pairs)
        if x:
            out[key] = x
    return out


def parse_us_factors(factors: List[dict], sport: int) -> dict:
    """НХЛ/НБА: {'ml': {home, away}, 'totals': {ln: {over, under}},
    'spreads': {'home': {pt: кэф}, 'away': {pt: кэф}}}.
    НХЛ: только то, что совпадает с итоговым счётом (с ОТ): победа с ОТ,
    форы ±1.5 (разница 2+ — только в основное время), тоталы, где ничья за
    60 минут невозможна на границе (L − 0.5 нечётное: 3.5, 5.5, 7.5)."""
    fs = {f["f"]: f for f in factors if f.get("v")}
    out: dict = {}
    h, a = F_ML[sport]
    if h in fs and a in fs:
        out["ml"] = {"home": fs[h]["v"], "away": fs[a]["v"]}
    tot = _pairs(fs, TOTALS)
    if sport == HOCKEY:
        tot = {ln: v for ln, v in tot.items() if float(ln) % 1 == 0.5 and int(float(ln)) % 2 == 1}
    if tot:
        out["totals"] = tot
    sp: dict = {}
    for f1, f2 in HANDICAPS:
        for f, side in ((f1, "home"), (f2, "away")):
            if f in fs and _line(fs[f].get("pt")) is not None:
                pt = f"{float(fs[f]['pt']):g}"
                if sport == HOCKEY and abs(abs(float(pt)) - 1.5) > 1e-9:
                    continue
                sp.setdefault(side, {})[pt] = fs[f]["v"]
    if sp:
        out["spreads"] = sp
    if sport == BASKETBALL:           # инд. тоталы НБА (если есть в линии)
        for key, pairs in (("team1", TEAM1), ("team2", TEAM2)):
            x = _pairs(fs, pairs)
            if x:
                out.setdefault(key, x)
    if sport == HOCKEY:
        reg = parse_reg(fs)
        if reg:
            out["reg"] = reg
    return out


def parse_reg(fs: Dict[int, dict]) -> dict:
    """НХЛ у Пари/Фонбета: рынки ОСНОВНОГО времени целиком — 1X2, двойной шанс,
    тоталы (и целые, с возвратом), форы, инд. тоталы (есть только в росписи матча)."""
    reg: dict = {}
    x = {k: fs[f]["v"] for f, k in F_1X2.items() if f in fs}
    if len(x) == 3:
        reg["1x2"] = x
    x = {k: fs[f]["v"] for f, k in F_DC.items() if f in fs}
    if x:
        reg["dc"] = x
    for key, pairs in (("totals", TOTALS), ("team1", TEAM1), ("team2", TEAM2)):
        x = _pairs(fs, pairs)
        if x:
            reg[key] = x
    sp: dict = {}
    for f1, f2 in HANDICAPS:
        for f, side in ((f1, "home"), (f2, "away")):
            if f in fs and _line(fs[f].get("pt")) is not None:
                sp.setdefault(side, {})[f"{float(fs[f]['pt']):g}"] = fs[f]["v"]
    if sp:
        reg["spreads"] = sp
    return reg


def parse_us(data: dict) -> Dict[str, List["RuEvent"]]:
    """{'hockey': [...], 'basketball': [...], 'khl': [...]} — матчи НХЛ/НБА/КХЛ
    (не кибер). У хоккея из того же ответа цепляем тоталы периодов (дочерние
    события kind 100101/100102/100103) в odds['periods']['1'..'3']."""
    sports = {s["id"]: s for s in data.get("sports", [])}
    factors = {c["e"]: c.get("factors", []) for c in data.get("customFactors", [])}
    blocked = {b["eventId"] for b in data.get("eventBlocks", []) if b.get("state") == "blocked"}
    out: Dict[str, List[RuEvent]] = {"hockey": [], "basketball": [], "khl": []}
    mains: Dict[int, dict] = {}
    for e in data.get("events", []):
        if e.get("level") != 1 or e.get("place") != "line" or e["id"] in blocked:
            continue
        s = sports.get(e.get("sportId")) or {}
        root = s.get("parentId")
        name = s.get("name") or ""
        if root == HOCKEY and "КХЛ" in name and "Фонбет" not in name:
            league = "khl"          # «Чемпионат КХЛ»; спецставки Фонбета — не матчи
        elif root in US_LEAGUE and name.startswith(US_LEAGUE[root] + "."):
            league = "hockey" if root == HOCKEY else "basketball"
        else:
            continue
        if not e.get("team1") or not e.get("team2") or e.get("kind") != 1:
            continue
        odds = parse_us_factors(factors.get(e["id"], []), root)
        if odds:
            odds["eid"] = e["id"]      # для росписи матча (инд. тоталы)
            mains[e["id"]] = odds
            out[league].append(
                RuEvent(e["team1"], e["team2"],
                        datetime.fromtimestamp(e.get("startTime", 0), timezone.utc),
                        s.get("name", ""), odds))
    for e in data.get("events", []):
        kid = e.get("kind")
        if kid in PERIODS and e.get("parentId") in mains and e["id"] not in blocked:
            fs = {f["f"]: f for f in factors.get(e["id"], []) if f.get("v")}
            p = PERIODS[kid]
            dst = mains[e["parentId"]]
            dst.setdefault("periods_eid", {})[p] = e["id"]   # для росписи (ИТБ Fonbet)
            t = _pairs(fs, TOTALS)
            if t:
                dst.setdefault("periods", {})[p] = t
            # инд. тоталы периодов (есть в линии НХЛ): pteam[p][team1/team2]
            for key, pairs in (("team1", TEAM1), ("team2", TEAM2)):
                x = _pairs(fs, pairs)
                if x:
                    dst.setdefault("pteam", {}).setdefault(p, {})[key] = x
            # форы периодов: pspreads[p][home/away][линия]
            sp: dict = {}
            for f1, f2 in HANDICAPS:
                for f, side in ((f1, "home"), (f2, "away")):
                    if f in fs and _line(fs[f].get("pt")) is not None:
                        sp.setdefault(side, {})[f"{float(fs[f]['pt']):g}"] = fs[f]["v"]
            if sp:
                dst.setdefault("pspreads", {})[p] = sp
    return out


PERIODS = {100101: "1", 100102: "2", 100103: "3"}


@dataclass
class RuEvent:
    home: str
    away: str
    start: datetime
    league: str
    odds: dict = field(default_factory=dict)   # + "corners"/"cards": {линия: {over, under}}


def parse_line(data: dict) -> List[RuEvent]:
    """Футбольные матчи (предматч) из ответа events/list."""
    sports = {s["id"]: s for s in data.get("sports", [])}

    def root(sid):
        s, seen = sports.get(sid), 0
        while s and s.get("parentId") and seen < 10:
            s, seen = sports.get(s["parentId"]), seen + 1
        return s["id"] if s else None

    factors = {c["e"]: c.get("factors", []) for c in data.get("customFactors", [])}
    blocked = {b["eventId"] for b in data.get("eventBlocks", []) if b.get("state") == "blocked"}
    out: Dict[int, RuEvent] = {}
    for e in data.get("events", []):
        if e.get("level") != 1 or e.get("place") != "line" or e["id"] in blocked:
            continue
        if root(e.get("sportId")) != FOOTBALL or not e.get("team1") or not e.get("team2"):
            continue
        odds = parse_factors(factors.get(e["id"], []))
        if not odds:
            continue
        out[e["id"]] = RuEvent(e["team1"], e["team2"],
                               datetime.fromtimestamp(e.get("startTime", 0), timezone.utc),
                               sports.get(e.get("sportId"), {}).get("name", ""), odds)
    for e in data.get("events", []):
        kind = SUB_KINDS.get(e.get("kind"))
        if kind and e.get("parentId") in out and e["id"] not in blocked:
            t = _pairs({f["f"]: f for f in factors.get(e["id"], []) if f.get("v")}, TOTALS)
            if t:
                out[e["parentId"]].odds[kind] = t
    return list(out.values())


class RuBooks:
    """Линии Пари/Фонбета с кэшем на диске (по умолчанию 5 минут)."""

    def __init__(self, books=None, directory: str = "hist/rubk",
                 ttl: Optional[float] = None, get: Callable[[str], bytes] = _get,
                 clock: Callable[[], float] = time.time):
        raw = books if books is not None else os.environ.get("FOOTY_RU_BOOKS", "pari,fonbet,marathon")
        self.books = [b.strip() for b in (raw.split(",") if isinstance(raw, str) else raw)
                      if b.strip() in BOOKS]
        self.dir = directory
        self.ttl = ttl if ttl is not None else float(os.environ.get("FOOTY_RU_TTL", 300))
        self.get = get
        self.clock = clock
        self._mem: Dict[str, tuple] = {}

    def _hosts(self, book: str) -> List[str]:
        cfg = BOOKS[book]
        try:
            urls = json.loads(self.get(cfg["site"] + "/urls.json"))
            hosts = [h for q in (urls.get("lineQueues") or [urls.get("line") or []]) for h in q]
        except Exception:
            hosts = []
        return ["https:" + h if h.startswith("//") else h for h in hosts]

    def events(self, book: str) -> List[RuEvent]:
        if book == "marathon":
            return []
        now = self.clock()
        hit = self._mem.get(book)
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        path = os.path.join(self.dir, f"{book}.json")
        evs = None
        if os.path.isfile(path) and now - os.path.getmtime(path) < self.ttl:
            evs = _load(path)
        if evs is None:
            scope = BOOKS[book]["scope"]
            for host in self._hosts(book)[:4]:
                try:
                    data = json.loads(self.get(
                        f"{host}/events/list?lang=ru&version=0&scopeMarket={scope}"))
                    evs = parse_line(data)
                    try:   # НХЛ/НБА — из того же ответа, без лишнего запроса
                        us = parse_us(data)
                        os.makedirs(self.dir, exist_ok=True)
                        for sport, xs in us.items():
                            _dump(os.path.join(self.dir, f"{book}_{sport}.json"), xs)
                        self._mem[f"{book}_us"] = (now, us)
                    except Exception:
                        pass
                    break
                except Exception:
                    continue
            if evs:
                os.makedirs(self.dir, exist_ok=True)
                _dump(path, evs)
            elif os.path.isfile(path):   # сервер недоступен — старая линия лучше пустой
                evs = _load(path)
        self._mem[book] = (now, evs or [])
        return evs or []

    def us_events(self, book: str, sport: str) -> List[RuEvent]:
        """Матчи НХЛ/НБА конторы (обновляются вместе с футбольной линией)."""
        if book == "marathon":
            return []
        self.events(book)
        hit = self._mem.get(f"{book}_us")
        if hit and self.clock() - hit[0] < self.ttl:
            return hit[1].get(sport, [])
        return _load(os.path.join(self.dir, f"{book}_{sport}.json")) or []

    def us_prices(self, sport: str, home: str, away: str, start: str) -> Dict[str, dict]:
        """{контора: кэфы} по матчу НХЛ/НБА (англ. полные названия команд)."""
        from ..coupon import team_score
        from ..ru_names import ru
        try:
            ko = datetime.fromisoformat(start.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return {}

        def score(a: str, b: str) -> float:
            return max(team_score(a, b), team_score(a, ru(b)))
        out = {}
        for book in self.books:
            best, best_s = None, 0.0
            for e in self.us_events(book, sport):
                if abs((e.start - ko).total_seconds()) > 3 * 3600:
                    continue
                sh, sa = score(e.home, home), score(e.away, away)
                s = (sh + sa) / 2 if min(sh, sa) >= 0.5 else 0.0
                if s > best_s:
                    best, best_s = e, s
            if best is not None and best_s >= 0.6:
                out[book] = best.odds
                if best.odds.get("eid"):
                    try:   # инд. тоталы есть только в росписи матча — один запрос
                        if sport in ("hockey", "khl"):
                            self._add_team_totals(book, best.odds)
                            self._add_period_team_totals(book, best.odds)
                        else:
                            self._add_bb_team_totals(book, best.odds)
                    except Exception:
                        pass
        return out

    def event_factors(self, book: str, eid: int) -> Dict[int, dict]:
        """Исходы основного события из росписи матча (кэш на диске, как линия)."""
        path = os.path.join(self.dir, f"{book}_ev_{eid}.json")
        now = self.clock()
        if os.path.isfile(path) and now - os.path.getmtime(path) < self.ttl:
            with open(path, encoding="utf-8") as f:
                return {int(k): v for k, v in json.load(f).items()}
        scope = BOOKS[book]["scope"]
        for host in self._hosts(book)[:3]:
            try:
                data = json.loads(self.get(f"{host}/events/event?lang=ru&version=0"
                                           f"&eventId={eid}&scopeMarket={scope}"))
            except Exception:
                continue
            fs = {}
            for c in data.get("customFactors") or []:
                if c.get("e") == eid:
                    fs = {f["f"]: f for f in c.get("factors", []) if f.get("v")}
            os.makedirs(self.dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(fs, f)
            return fs
        return {}

    def _add_team_totals(self, book: str, odds: dict) -> None:
        reg = odds.setdefault("reg", {})
        if reg.get("team1") or reg.get("team2"):
            return
        full = parse_reg(self.event_factors(book, odds["eid"]))
        for k, v in full.items():     # роспись полнее линии — дополняем всё
            if isinstance(v, dict):
                reg.setdefault(k, {})
                for kk, vv in v.items():
                    reg[k].setdefault(kk, vv)

    def _add_period_team_totals(self, book: str, odds: dict) -> None:
        """ИТБ периодов из росписи дочернего события (у Fonbet в линии их нет,
        в росписи есть). Только p1/p2 — их используют доп. рынки; кэш на диске,
        бесплатно. Если в линии уже есть (Пари) — запрос не делается."""
        for p, eid in (odds.get("periods_eid") or {}).items():
            if p not in ("1", "2"):
                continue
            have = (odds.get("pteam") or {}).get(p) or {}
            if have.get("team1") and have.get("team2"):
                continue
            fs = {f: v for f, v in self.event_factors(book, eid).items() if v.get("v")}
            for key, pairs in (("team1", TEAM1), ("team2", TEAM2)):
                if have.get(key):
                    continue
                x = _pairs(fs, pairs)
                if x:
                    odds.setdefault("pteam", {}).setdefault(p, {})[key] = x

    def _add_bb_team_totals(self, book: str, odds: dict) -> None:
        """Инд. тоталы НБА из росписи матча — отдельно, без reg-рынков хоккея."""
        if odds.get("team1") or odds.get("team2"):
            return
        fs = {int(k): v for k, v in self.event_factors(book, odds["eid"]).items()}
        fsv = {f: fs[f] for f in fs if fs[f].get("v")}
        for key, pairs in (("team1", TEAM1), ("team2", TEAM2)):
            x = _pairs(fsv, pairs)
            if x:
                odds.setdefault(key, x)

    def find(self, book: str, home: str, away: str, kickoff: str) -> Optional[RuEvent]:
        """Матч конторы для нашего (англ. названия) по времени ±3 ч и названиям."""
        from ..coupon import team_score
        try:
            ko = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            ko = None
        best, best_s = None, 0.0
        for e in self.events(book):
            if ko is not None and abs((e.start - ko).total_seconds()) > 3 * 3600:
                continue
            if "U19" in e.home or "(ж)" in e.home or "U21" in e.home:
                continue
            sh, sa = team_score(e.home, home), team_score(e.away, away)
            s = (sh + sa) / 2 if max(sh, sa) >= 0.85 and min(sh, sa) >= 0.5 else 0.0
            if s > best_s:
                best, best_s = e, s
        return best if best_s >= 0.7 else None

    def prices(self, home: str, away: str, kickoff: str,
               competition: str = "") -> Dict[str, dict]:
        """{контора: кэфы} по матчу; конторы без матча пропускаются."""
        out = {}
        for b in self.books:
            try:
                if b == "marathon":
                    odds = self.marathon(home, away, competition)
                else:
                    e = self.find(b, home, away, kickoff)
                    odds = e.odds if e is not None else None
            except Exception:
                odds = None
            if odds:
                out[b] = odds
        return out

    # ------------------------------------------------------------ Марафон
    def _cached_text(self, name: str, url: str) -> str:
        now = self.clock()
        hit = self._mem.get(name)
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        text = self.get(url)
        text = text.decode("utf-8", "replace") if isinstance(text, bytes) else text
        self._mem[name] = (now, text)
        return text

    def marathon(self, home: str, away: str, competition: str) -> Optional[dict]:
        from ..coupon import team_score
        lg = MARATHON_LEAGUES.get(competition)
        if not lg:
            return None
        site = BOOKS["marathon"]["site"] + "/su/betting/"
        page = self._cached_text(f"mar:{competition}", site + lg)
        best, best_s = None, 0.0
        for path in set(re.findall(r'data-event-path="([^"]+)"', page)):
            m = re.search(r"/([^/]+)\+vs\+([^/]+)\+-\+\d+$", path)
            if not m:
                continue
            h, a = (x.replace("+", " ") for x in m.groups())
            sh, sa = team_score(h, home), team_score(a, away)
            sc = (sh + sa) / 2 if max(sh, sa) >= 0.85 and min(sh, sa) >= 0.5 else 0.0
            if sc > best_s:
                best, best_s = path, sc
        if best is None or best_s < 0.7:
            return None
        return parse_marathon(self._cached_text(f"mar:{best}", site + best))


_MAR_KEY = re.compile(r'data-selection-key="\d+@(?:ADD_\d+\.)?([A-Za-z_()\-]+?)\d*\.([^"]+)"')
_MAR_PRICE = re.compile(r'"epr":"([\d.]+)"')


def parse_marathon(page: str) -> dict:
    """Кэфы со страницы матча Марафона (data-sel стоит ПЕРЕД своим ключом)."""
    import html as _html
    out: dict = {}
    for m in _MAR_KEY.finditer(page):
        market, sel = m.group(1), m.group(2)
        k = page.rfind("data-sel='", 0, m.start())
        p = _MAR_PRICE.search(_html.unescape(page[k:k + 500])) if k >= 0 else None
        if not p:
            continue
        price = float(p.group(1))
        if market == "Match_Result":
            key = {"1": "home", "draw": "draw", "3": "away"}.get(sel)
            if key:
                out.setdefault("1x2", {}).setdefault(key, price)
        elif market == "Result":
            key = {"HD": "1X", "HA": "12", "AD": "X2"}.get(sel)
            if key:
                out.setdefault("dc", {}).setdefault(key, price)
        elif market == "Both_Teams_To_Score" and sel in ("yes", "no"):
            out.setdefault("btts", {}).setdefault(sel, price)
        else:
            dst = {"Total_Goals": "totals", "Total_Goals_(First_Team)": "team1",
                   "Total_Goals_(Second_Team)": "team2", "Total_Corners": "corners",
                   "Total_Yellow_Cards": "cards"}.get(market)
            mm = re.fullmatch(r"(Under|Over)_([\d.]+)", sel)
            # только x.5: целые линии у Марафона бывают и в 3-исходных рынках
            # («меньше 3 / ровно 3 / больше 3») — их легко перепутать с азиатскими
            if dst and mm and float(mm.group(2)) % 1 == 0.5:
                ln = _line(mm.group(2))
                ou = "over" if mm.group(1) == "Over" else "under"
                out.setdefault(dst, {}).setdefault(ln, {}).setdefault(ou, price)
    for k in ("totals", "team1", "team2", "corners", "cards"):
        if k in out:
            out[k] = {ln: v for ln, v in out[k].items() if len(v) == 2}
    if len(out.get("1x2", {})) < 3:
        out.pop("1x2", None)
    try:
        out["combos"] = parse_marathon_combos(page)
    except Exception:
        pass
    return {k: v for k, v in out.items() if v}


# комбо Марафона: рынок -> (исход, второе условие); линия тотала — из подписи строки
_MAR_COMBO = {
    "FirstTeamWinAndTotal": "П1", "SecondTeamWinAndTotal": "П2", "DrawAndTotal": "X",
    "FirstTeamWinOrDrawAndTotal": "1X", "SecondTeamWinOrDrawAndTotal": "X2",
    "FirstOrSecondTeamWinAndTotal": "12", "BothTeamToScoreAndTotal": "обе забьют",
}
_MAR_BTTS = {"First_Team_To_Win": "П1", "Second_Team_To_Win": "П2", "Draw": "X",
             "First_Team_To_Win_Or_Draw": "1X", "Second_Team_To_Win_Or_Draw": "X2",
             "First_Team_To_Win_Or_Second_Team_To_Win": "12"}
_MAR_COMBO_KEY = re.compile(
    r'data-selection-key="\d+@(?:(\w+?AndTotal)(Over|Under)\d*|Both_Teams_To_Score___(\w+?))\.yes"')


def parse_marathon_combos(page: str) -> Dict[str, float]:
    """{«П1 и ТБ 2.5»: 2.06, «1X и обе забьют»: 2.4, …} — коды как в combos.py.
    Линия тотала берётся из подписи строки («… + тотал больше 2.5»): номер в
    ключе Марафона (Over0/Over1…) — лишь порядковый."""
    import html as _html
    out: Dict[str, float] = {}
    for m in _MAR_COMBO_KEY.finditer(page):
        k = page.rfind("<tr", 0, m.start())
        if k < 0:
            continue
        row = page[k:m.end()]
        lab = re.search(r"rowLabel\"?\s*>\s*<span>([^<]+)</span>", row)
        p = _MAR_PRICE.search(_html.unescape(row[row.rfind("data-sel='"):]))
        if not p:
            continue
        price = float(p.group(1))
        if m.group(1):
            first = _MAR_COMBO.get(m.group(1))
            ln = re.search(r"тотал (?:больше|меньше) (\d+(?:\.\d+)?)", _html.unescape(lab.group(1))) \
                if lab else None
            if not first or not ln or float(ln.group(1)) % 1 != 0.5:
                continue
            code = f"{first} и {'ТБ' if m.group(2) == 'Over' else 'ТМ'} {float(ln.group(1)):g}"
        else:
            first = _MAR_BTTS.get(m.group(3))
            if not first:
                continue
            code = f"{first} и обе забьют"
        out.setdefault(code, price)
    return out


def _dump(path: str, evs: List[RuEvent]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"home": e.home, "away": e.away, "start": e.start.isoformat(),
                    "league": e.league, "odds": e.odds} for e in evs], f, ensure_ascii=False)


def _load(path: str) -> Optional[List[RuEvent]]:
    try:
        with open(path, encoding="utf-8") as f:
            return [RuEvent(x["home"], x["away"], datetime.fromisoformat(x["start"]),
                            x.get("league", ""), x["odds"]) for x in json.load(f)]
    except Exception:
        return None


def price_for(odds: dict, group: str, label: str, side: Optional[str] = None) -> Optional[float]:
    """Кэф конторы для строки market_rows (group/label как в service.market_rows)."""
    import re
    if not odds:
        return None
    if group == "1x2":
        k = "draw" if label == "Ничья" else ("home" if label.startswith("П1") else "away")
        return (odds.get("1x2") or {}).get(k)
    if group == "dc":
        return (odds.get("dc") or {}).get(label)
    if group == "btts":
        return (odds.get("btts") or {}).get("yes" if label.endswith("да") else "no")
    m = re.match(r"^(ТБ|ТМ|ИТБ|ИТМ) ([\d.]+)", label)
    if not m:
        return None
    ou = "over" if m.group(1) in ("ТБ", "ИТБ") else "under"
    ln = m.group(2)
    if group == "team":
        src = odds.get("team1" if side == "home" else "team2") or {}
    elif group in ("corners", "cards"):
        src = odds.get(group) or {}
    else:
        src = odds.get("totals") or {}
    return (src.get(ln) or {}).get(ou)
