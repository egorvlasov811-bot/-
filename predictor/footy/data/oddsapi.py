"""Коэффициенты букмекеров через The Odds API (the-odds-api.com).

Бесплатный тариф — 500 кредитов в месяц; один запрос `odds` стоит
(число рынков × число регионов) кредитов, т.е. h2h+totals по региону eu = 2.
Ключ клади в .env как ODDS_API_KEY.

Возвращаем кэфы в формате движка ({'1x2': {...}, 'totals': {'2.5': {...}}}),
собранные по всем конторам одним из способов:
  * best — лучший кэф на каждый исход среди контор (line shopping, для value);
  * avg  — средний кэф (честная «рыночная» цена);
  * <ключ конторы> — кэфы конкретного букмекера (напр. pinnacle, bet365).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .http import HttpClient, HttpError, client_from_env

BASE_URL = "https://api.the-odds-api.com/v4"

# рабочий ключ, найденный пробой /sports; живёт в процессе (сессию),
# перезапуск сервиса сбрасывает — смена ключей в .env подхватывается
_SESSION_WORKING_KEY: Optional[str] = None

# коды турниров (football-data.org / football-data.co.uk) -> ключ The Odds API
SPORT_KEYS = {
    "CL": "soccer_uefa_champs_league",
    "EL": "soccer_uefa_europa_league",
    "ECL": "soccer_uefa_europa_conference_league",
    "PL": "soccer_epl", "E0": "soccer_epl",
    "ELC": "soccer_efl_champ", "E1": "soccer_efl_champ",
    "PD": "soccer_spain_la_liga", "SP1": "soccer_spain_la_liga",
    "BL1": "soccer_germany_bundesliga", "D1": "soccer_germany_bundesliga",
    "SA": "soccer_italy_serie_a", "I1": "soccer_italy_serie_a",
    "FL1": "soccer_france_ligue_one", "F1": "soccer_france_ligue_one",
    "DED": "soccer_netherlands_eredivisie", "N1": "soccer_netherlands_eredivisie",
    "PPL": "soccer_portugal_primeira_liga", "P1": "soccer_portugal_primeira_liga",
    "BSA": "soccer_brazil_campeonato", "BRA": "soccer_brazil_campeonato",
    "ARG": "soccer_argentina_primera_division",
    "MLS": "soccer_usa_mls", "USA": "soccer_usa_mls",
    "LMX": "soccer_mexico_ligamx", "MEX": "soccer_mexico_ligamx",
    "J1": "soccer_japan_j_league", "JPN": "soccer_japan_j_league",
    "CSL": "soccer_china_superleague", "CHN": "soccer_china_superleague",
}


def sport_key(competition: str) -> str:
    """Код турнира -> ключ The Odds API (ключ soccer_* пропускается как есть)."""
    c = (competition or "").strip()
    if c.startswith(("soccer_", "icehockey_", "basketball_")):
        return c
    if c.upper() in SPORT_KEYS:
        return SPORT_KEYS[c.upper()]
    raise ValueError(f"Нет ключа The Odds API для турнира {competition!r}. "
                     f"Известны: {', '.join(sorted(SPORT_KEYS))} "
                     "или передай ключ soccer_* напрямую.")


@dataclass
class EventOdds:
    home: str
    away: str
    commence: str
    odds: dict = field(default_factory=dict)   # формат движка (по mode)
    books: int = 0                             # сколько контор дали цену
    fair: dict = field(default_factory=dict)   # «честная» линия: Pinnacle или среднее
    avg: dict = field(default_factory=dict)    # средние кэфы (цена «обычной» конторы)
    per_book: dict = field(default_factory=dict)  # {контора: кэфы в формате движка}
    event_id: str = ""
    sport: str = ""


# биржи берут комиссию с выигрыша — их «сырой» кэф завышает выплату
EXCHANGE_COMMISSION = {"betfair_ex_eu": 0.05, "betfair_ex_uk": 0.05,
                       "betfair_ex_au": 0.05, "matchbook": 0.02, "smarkets": 0.02}


def net_price(book: str, price: float) -> float:
    """Кэф после комиссии биржи: 1 + (k − 1)·(1 − комиссия)."""
    c = EXCHANGE_COMMISSION.get(book, 0.0)
    return round(1 + (price - 1) * (1 - c), 3) if c else price


# доп. рынки (запрос по одному матчу): угловые и карточки — линии Pinnacle
PROP_MARKETS = {"alternate_totals_corners": "corners", "alternate_totals_cards": "cards"}

# суффиксы периодных рынков The Odds API: NHL p1/p2/p3, NBA h1/h2/q1..q4
PERIOD_SUFFIX = {"p1": "1", "p2": "2", "p3": "3",
                 "h1": "h1", "h2": "h2", "q1": "q1", "q2": "q2", "q3": "q3", "q4": "q4"}


def _team_total_side(oc: dict, home: str, away: str):
    """Инд. тотал: команда и over/under. Форматы The Odds API различаются:
    team_totals — name=команда, description=Over/Under; team_totals_p1 —
    наоборот (name=Over/Under, description=команда). Принимаем оба."""
    teams = {home: "team1", away: "team2"}
    name, desc = oc.get("name") or "", oc.get("description") or ""
    team = teams.get(name) or teams.get(desc)
    side = name.lower() if name.lower() in ("over", "under") else desc.lower()
    return (team, side) if team and side in ("over", "under") else (None, None)


def _collect(event: dict, mode: str) -> dict:
    """Сводит кэфы всех контор события в один словарь по способу mode."""
    home, away = event.get("home_team"), event.get("away_team")
    prices: Dict[tuple, List[float]] = {}
    for bm in event.get("bookmakers", []):
        if mode not in ("best", "avg") and bm.get("key") != mode:
            continue
        for mk in bm.get("markets", []):
            for oc in mk.get("outcomes", []):
                price = oc.get("price")
                if not price or price <= 1.0:
                    continue
                price = net_price(bm.get("key", ""), float(price))
                if mk.get("key") == "h2h":
                    sel = {home: "home", away: "away", "Draw": "draw"}.get(oc.get("name"))
                    if sel:
                        prices.setdefault(("1x2", sel), []).append(float(price))
                elif mk.get("key") == "spreads" and oc.get("point") is not None:
                    side = {home: "home", away: "away"}.get(oc.get("name"))
                    if side:
                        prices.setdefault(("spreads", f"{float(oc['point']):g}", side),
                                          []).append(price)
                elif mk.get("key") == "btts":
                    side = (oc.get("name") or "").lower()
                    if side in ("yes", "no"):
                        prices.setdefault(("btts", side), []).append(price)
                elif mk.get("key") in PROP_MARKETS and oc.get("point") is not None:
                    side = (oc.get("name") or "").lower()
                    if side in ("over", "under"):
                        prices.setdefault((PROP_MARKETS[mk["key"]], f"{float(oc['point']):g}", side),
                                          []).append(float(price))
                elif mk.get("key") in ("totals", "alternate_totals") and oc.get("point") is not None:
                    side = (oc.get("name") or "").lower()
                    if side in ("over", "under"):
                        ln = f"{float(oc['point']):g}"
                        if "." not in ln:
                            ln += ".0"
                        prices.setdefault(("totals", ln, side), []).append(float(price))
                elif mk.get("key") in ("team_totals", "alternate_team_totals") \
                        and oc.get("point") is not None:
                    team, side = _team_total_side(oc, home, away)
                    if team and side:
                        prices.setdefault((team, f"{float(oc['point']):g}", side),
                                          []).append(float(price))
                elif oc.get("point") is not None:
                    # периодные/половинные рынки: totals_p1, spreads_h1, …
                    base, _, suf = (mk.get("key") or "").rpartition("_")
                    period = PERIOD_SUFFIX.get(suf)
                    if not period:
                        continue
                    ln = f"{float(oc['point']):g}"
                    if base in ("totals", "alternate_totals"):
                        side = (oc.get("name") or "").lower()
                        if side in ("over", "under"):
                            prices.setdefault(("periods", period, ln, side),
                                              []).append(float(price))
                    elif base in ("spreads", "alternate_spreads"):
                        side = {home: "home", away: "away"}.get(oc.get("name"))
                        if side:
                            prices.setdefault(("pspreads", period, side, ln),
                                              []).append(float(price))
                    elif base in ("team_totals", "alternate_team_totals"):
                        team, side = _team_total_side(oc, home, away)
                        if team and side:
                            prices.setdefault(("pteam", period, team, ln, side),
                                              []).append(float(price))
    agg = _robust_best if mode == "best" else (lambda xs: sum(xs) / len(xs))
    out: dict = {}
    for key, xs in prices.items():
        val = round(agg(xs), 3)
        if key[0] == "1x2":
            out.setdefault("1x2", {})[key[1]] = val
        elif key[0] == "btts":
            out.setdefault("btts", {})[key[1]] = val
        elif key[0] == "spreads":
            out.setdefault("spreads", {}).setdefault(key[2], {})[key[1]] = val
        elif key[0] in ("corners", "cards"):
            out.setdefault(key[0], {}).setdefault(key[1], {})[key[2]] = val
        elif key[0] in ("team1", "team2"):
            out.setdefault(key[0], {}).setdefault(key[1], {})[key[2]] = val
        elif key[0] == "periods":
            out.setdefault("periods", {}).setdefault(key[1], {}) \
               .setdefault(key[2], {})[key[3]] = val
        elif key[0] == "pspreads":
            out.setdefault("pspreads", {}).setdefault(key[1], {}) \
               .setdefault(key[2], {})[key[3]] = val
        elif key[0] == "pteam":
            out.setdefault("pteam", {}).setdefault(key[1], {}) \
               .setdefault(key[2], {}).setdefault(key[3], {})[key[4]] = val
        else:
            out.setdefault("totals", {}).setdefault(key[1], {})[key[2]] = val
    # двухисходный рынок (NHL с овертаймом) — отдельно как «ml»
    if "1x2" in out and set(out["1x2"]) == {"home", "away"}:
        out["ml"] = out.pop("1x2")
    # полупустые рынки (только одна сторона) бесполезны для value — убираем
    if "1x2" in out and len(out["1x2"]) < 3:
        del out["1x2"]
    if "btts" in out and len(out["btts"]) < 2:
        del out["btts"]
    for m in ("totals", "corners", "cards"):
        if m in out:
            out[m] = {k: v for k, v in out[m].items() if len(v) == 2}
            if not out[m]:
                del out[m]
    return out


# цена дальше медианы конторы больше чем на 15% по «марже» — почти всегда
# устаревшая линия или ошибка, а не реальный шанс (её срежут/не примут)
OUTLIER_RATIO = 1.15


def _robust_best(xs: List[float]) -> float:
    """Лучший кэф без выбросов: отбрасываем цены, где прибыль (кэф−1) выше
    медианной больше чем в OUTLIER_RATIO раз."""
    ys = sorted(xs)
    med = ys[len(ys) // 2] if len(ys) % 2 else (ys[len(ys) // 2 - 1] + ys[len(ys) // 2]) / 2
    ok = [x for x in ys if (x - 1) <= (med - 1) * OUTLIER_RATIO] or ys
    return max(ok)


def _merge_fair(sharp: dict, avg: dict) -> dict:
    """Честная линия: Pinnacle, а рынки/линии, которых у него нет, — среднее
    по конторам (напр. у Pinnacle тотал 2.75, а у остальных 2.5)."""
    out = {}
    for m in ("1x2", "ml", "btts"):
        if sharp.get(m) or avg.get(m):
            out[m] = sharp.get(m) or avg.get(m)
    for m in ("corners", "cards"):
        x = dict(avg.get(m) or {})
        x.update(sharp.get(m) or {})
        if x:
            out[m] = x
    for m in ("totals", "spreads"):
        x = dict(avg.get(m) or {})
        for side, lines in (sharp.get(m) or {}).items() if m == "spreads" else ():
            x.setdefault(side, {}).update(lines)
        if m == "totals":
            x.update(sharp.get(m) or {})
        if x:
            out[m] = x
    return out


class OddsApiProvider:
    def __init__(self, api_key: Optional[str] = None,
                 http: Optional[HttpClient] = None, regions: str = "eu"):
        # ключей может быть несколько через запятую: кончились кредиты на одном —
        # берём следующий
        raw = api_key or os.environ.get("ODDS_API_KEY", "")
        self.keys = [k.strip() for k in raw.split(",") if k.strip()]
        self._i = 0
        self._resolved = False
        if not self.keys:
            raise RuntimeError(
                "Нет ключа The Odds API. Зарегистрируйся на https://the-odds-api.com "
                "(бесплатно 500 кредитов/мес) и впиши ODDS_API_KEY в .env.")
        self.regions = regions
        if http is None:
            http = client_from_env()
            # кэфы двигаются, но кредиты дороже — кэш 30 минут
            http.ttl = float(os.environ.get("FOOTY_ODDS_CACHE_TTL", 1800))
        self.http = http

    @property
    def api_key(self) -> str:
        return self.keys[self._i]

    def _get_working_key(self) -> Optional[int]:
        """Первый рабочий ключ (проба /sports бесплатна): кэшируется на сессию
        (процесс), чтобы не бить мёртвые ключи каждым снимком. Перезапуск
        сервиса сбрасывает кэш; смена пула в .env тоже (кэша нет в новых keys).
        Сеть упала/иная ошибка → None (остаётся реактивная ротация на 401).
        Все ключи 401 → честная ошибка со списком остатков кредитов."""
        global _SESSION_WORKING_KEY
        if _SESSION_WORKING_KEY in self.keys:
            return self.keys.index(_SESSION_WORKING_KEY)
        import requests
        for i, k in enumerate(self.keys):
            try:
                r = requests.get(f"{BASE_URL}/sports", params={"apiKey": k},
                                 timeout=15)
            except Exception:
                return None      # сеть упала — остаётся реактивная ротация
            if r.status_code == 200:
                # /sports отдаёт 200 и при нуле кредитов — рабочий только
                # если x-requests-remaining > 0 (на /odds нулевой ключ даст 401)
                try:
                    rem = int(r.headers.get("x-requests-remaining") or 0)
                except (TypeError, ValueError):
                    rem = 0
                if rem > 0:
                    _SESSION_WORKING_KEY = k
                    return i
                continue
            if r.status_code != 401:
                return None
        raise RuntimeError(
            "Все ключи The Odds API неверны или на нуле. Остатки кредитов: "
            + ", ".join(f"{k[:4]}…={r}" for k, r in
                        zip(self.keys, self.remaining_by_key())))

    def _get(self, url: str, params: dict):
        """Запрос с текущим ключом; 401 (кредиты кончились / ключ неверный) —
        переходим к следующему ключу; все на нуле — честная ошибка."""
        if not self._resolved:
            self._resolved = True
            idx = self._get_working_key()
            if idx is not None:
                self._i = idx
        last = None
        for _ in range(len(self.keys)):
            try:
                return self.http.get_json(url, params={**params, "apiKey": self.api_key})
            except HttpError as e:
                if "HTTP 401" not in str(e):
                    raise
                last = e
                if self._i + 1 >= len(self.keys):
                    break
                self._i += 1
        raise RuntimeError(
            f"Все ключи The Odds API на нуле/неверны ({last}). Остатки кредитов: "
            + ", ".join(f"{k[:4]}…={r}" for k, r in
                        zip(self.keys, self.remaining_by_key())))

    def remaining_by_key(self) -> List[Optional[int]]:
        out = []
        for k in self.keys:
            try:
                import requests
                r = requests.get(f"{BASE_URL}/sports", params={"apiKey": k}, timeout=15)
                out.append(int(r.headers.get("x-requests-remaining")))
            except Exception:
                out.append(None)
        return out

    def remaining(self) -> Optional[int]:
        """Остаток кредитов за месяц по всем ключам (запрос /sports бесплатный)."""
        xs = [x for x in self.remaining_by_key() if x is not None]
        return sum(xs) if xs else None

    def event_market(self, sport: str, event_id: str, market: str = "btts") -> dict:
        """Доп. рынок одного матча (напр. «обе забьют»): 1 кредит за матч.

        Возвращает {'best','fair','avg','per_book'} в формате движка.
        """
        data = self._get(
            f"{BASE_URL}/sports/{sport}/events/{event_id}/odds",
            {"regions": self.regions, "markets": market, "oddsFormat": "decimal"})
        if not isinstance(data, dict) or not data.get("bookmakers"):
            return {}
        avg = _collect(data, "avg")
        return {"best": _collect(data, "best"),
                "fair": _merge_fair(_collect(data, "pinnacle"), avg) or avg,
                "avg": avg,
                "per_book": {bm["key"]: _collect(data, bm["key"])
                             for bm in data["bookmakers"] if bm.get("key")}}

    def sports(self) -> list:
        """Активные виды спорта/турниры (бесплатный запрос, кредиты не тратит)."""
        data = self._get(f"{BASE_URL}/sports", {})
        return [s for s in data if s.get("active")] if isinstance(data, list) else []

    def raw_events(self, competition: str, markets: str = "h2h,totals") -> list:
        data = self._get(
            f"{BASE_URL}/sports/{sport_key(competition)}/odds",
            {"regions": self.regions, "markets": markets, "oddsFormat": "decimal",
             "dateFormat": "iso"})
        return data if isinstance(data, list) else []

    def events(self, competition: str, mode: str = "best",
               now: Optional[datetime] = None, markets: str = "h2h,totals") -> List[EventOdds]:
        """Ближайшие матчи турнира с кэфами, сведёнными по способу mode.

        Уже начавшиеся матчи отбрасываются: API отдаёт и live-кэфы, а в них
        учтён текущий счёт — смешивать их с предматчевой моделью нельзя.
        """
        now = now or datetime.now(timezone.utc)
        out = []
        for ev in self.raw_events(competition, markets):
            try:
                ko = datetime.fromisoformat(ev.get("commence_time", "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if ko <= now:
                continue
            odds = _collect(ev, mode)
            books = sum(1 for bm in ev.get("bookmakers", [])
                        if mode in ("best", "avg") or bm.get("key") == mode)
            avg = _collect(ev, "avg")
            fair = _merge_fair(_collect(ev, "pinnacle"), avg)
            per_book = {bm["key"]: _collect(ev, bm["key"])
                        for bm in ev.get("bookmakers", []) if bm.get("key")}
            out.append(EventOdds(home=ev.get("home_team", ""),
                                 away=ev.get("away_team", ""),
                                 commence=ev.get("commence_time", ""),
                                 odds=odds, books=books, fair=fair, avg=avg,
                                 per_book=per_book, event_id=ev.get("id", ""),
                                 sport=ev.get("sport_key", "")))
        out.sort(key=lambda e: e.commence)
        return out


def best_book(per_book: dict, market: str, sel: str, line: Optional[str] = None
              ) -> Optional[Tuple[str, float]]:
    """(контора, кэф) с лучшей ценой на исход; market '1x2' | 'totals'."""
    best = None
    for book, o in (per_book or {}).items():
        x = (o.get(market) or {})
        price = (x.get(line) or {}).get(sel) if line else x.get(sel)
        if price and (best is None or price > best[1]):
            best = (book, float(price))
    return best


def odds_map(events: List[EventOdds]) -> Dict[tuple, dict]:
    """{(home, away): odds} — для нечёткого сопоставления с матчами."""
    return {(e.home, e.away): e.odds for e in events if e.odds}
