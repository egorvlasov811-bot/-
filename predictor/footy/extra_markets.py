"""Дополнительные рынки Pinnacle NHL/NBA.

Основной прогон тянет только h2h/totals/spreads. Здесь дозапрашиваются по
одному матчу: инд. тоталы команд, периодные тоталы и форы по периодам
(NHL p1/p2, NBA h1/q1). Охват (решение 2026-12-18 «только фикс 21:00,
все матчи»):
  * NHL: периодные ИТБ (team_totals_p1/p2) — для ВСЕХ матчей в любом
    прогоне (~2 кредита за матч); в фикс-снимке 21:00 МСК дополнительно
    totals_p1/spreads_p1 для всех матчей (+2 кредита); остальные рынки —
    только премиум-кандидаты;
  * NBA: в фикс-снимке 21:00 МСК totals_h1/spreads_h1 для всех матчей
    (+2 кредита); остальное — только премиум-кандидаты.
    team_totals_h1 Pinnacle не отдаёт (проверено живым запросом 18.12) —
    парсер готов, но рынок помечен «нет данных» в README.
Фикс-прогон детектируется по времени запуска (21:00 МСК ±30 мин, как
pari_lag._is_fixed): колонки-маркера в снимках нет.
Честная вероятность — Shin по сырой линии Pinnacle; цена — максимум из
Пари/Фонбет/Марафон (line-shopping). Только отображение и журнал
extra_lines: ничего не ставит.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MARKETS = {"hockey": ("team_totals", "team_totals_p1", "team_totals_p2",
                      "totals_p1", "totals_p2", "spreads_p1", "spreads_p2"),
           "basketball": ("team_totals", "team_totals_h1", "totals_h1", "totals_q1",
                          "spreads_h1", "spreads_q1"),
           # футбол: 1-й тайм. Ключи The Odds API — totals_h1/spreads_h1/
           # team_totals_h1 (first_half_* не существует, 422 проверено 18.12);
           # только премиум-матчи (~3 кредита/матч)
           "football": ("totals_h1", "spreads_h1", "team_totals_h1")}
# тот же фильтр, что у основных советов: коридор 1.2–1.8, EV ≥ +1%
PRICE_LO, PRICE_HI, MIN_EV = 1.2, 1.8, 0.01
SPORT_KEY = {"hockey": "icehockey_nhl", "basketball": "basketball_nba",
             "football": "soccer_epl"}   # футбол: точный ключ лиги в v.sport_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS extra_lines (
  id INTEGER PRIMARY KEY, sport TEXT, game_id TEXT, taken_at TEXT,
  market TEXT, side TEXT, point TEXT, fair REAL, ru REAL, ev REAL,
  home TEXT, away TEXT, start TEXT, prices TEXT, best_book TEXT,
  UNIQUE(sport, game_id, market, side, point)
);
"""

PERIOD_LABEL = {"1": "1-й период", "2": "2-й период", "3": "3-й период",
                "h1": "1-я половина", "h2": "2-я половина",
                "q1": "1-я четверть", "q2": "2-я четверть"}

FIXED_MSK_HOUR = 21          # плановый фикс-снимок (ai.footy.line-snapshot-fixed)
FIXED_TOL_MIN = 30
MSK = timezone(timedelta(hours=3))


def _fixed_run(now: datetime) -> bool:
    """Фикс-прогон 21:00 МСК (±30 мин) — детекция по времени запуска,
    колонки-маркера в снимках нет (тот же паттерн, что pari_lag._is_fixed)."""
    t = now.astimezone(MSK)
    return abs(t.hour * 60 + t.minute - FIXED_MSK_HOUR * 60) <= FIXED_TOL_MIN


def _premium_leg(v) -> bool:
    from . import vbank
    from .value import min_price
    return any(getattr(b, "ru", None) and b.prob >= vbank.PREMIUM_MIN_P
               and b.ru >= min_price(b.prob) for b in v.bets)


def football_view(d: dict, sport_key: str = ""):
    """Адаптер футбольного разбора (dict analyze_fixture) под collect():
    премиум-ноги — строки cards.card_picks с ценой RU (p≥80% + min_price),
    игра/кикофф/ru_odds — из разбора. sport_key — ключ лиги The Odds API
    (soccer_epl/soccer_uefa_champs_league/…) из odds_map события."""
    from types import SimpleNamespace
    from .cards import card_picks, _ru_best
    bets = []
    for r in (card_picks(d) or {}).get("rows") or []:
        b = _ru_best(r)
        if b:
            bets.append(SimpleNamespace(prob=r["prob"], ru=b[1]))
    return SimpleNamespace(
        bets=bets, ru_odds=d.get("ru_odds") or {}, sport_key=sport_key,
        game=SimpleNamespace(home=d.get("home", ""), away=d.get("away", ""),
                             start=d.get("kickoff", "")))


def _period_key(market: str) -> str:
    """totals_p1 / team_totals_p1 → «1» (ключ периодов), totals_h1 → «h1»."""
    p = market.rsplit("_", 1)[1]
    return {"p1": "1", "p2": "2", "p3": "3"}.get(p, p)


PERIOD_LABEL_FB = {"h1": "1-й тайм", "h2": "2-й тайм"}


def _period_label(period: str, sport: Optional[str] = None) -> str:
    if sport == "football":
        return PERIOD_LABEL_FB.get(period, period)
    return PERIOD_LABEL.get(period, period)


def _label(market: str, side: str, point: str, home: str, away: str,
           sport: Optional[str] = None) -> str:
    if market.startswith("team_totals"):
        team, ou = side.split("_", 1)
        who = home if team == "team1" else away
        base = f"{'ИТБ' if ou == 'over' else 'ИТМ'} {who} {point}"
        if market == "team_totals":
            return base
        return base + f" ({_period_label(_period_key(market), sport)})"
    period = _period_key(market)
    pl = _period_label(period, sport)
    if market.startswith("totals"):
        return f"{'ТБ' if side == 'over' else 'ТМ'} {point} ({pl})"
    who = home if side == "home" else away
    return f"Фора {who} {float(point):+g} ({pl})"


def _pairs(pin: dict, market: str):
    """Бинарные пары сырой линии Pinnacle: (side, point, {over/home: k, …})."""
    if market.startswith("team_totals"):
        src = pin if market == "team_totals" else \
            (pin.get("pteam") or {}).get(_period_key(market)) or {}
        for team in ("team1", "team2"):
            for ln, sd in (src.get(team) or {}).items():
                if sd.get("over") and sd.get("under"):
                    yield f"{team}_over", ln, {"over": sd["over"], "under": sd["under"]}
                    yield f"{team}_under", ln, {"over": sd["over"], "under": sd["under"]}
        return
    kind = market.split("_", 1)[0]
    period = _period_key(market)
    if kind == "totals":
        for ln, sd in ((pin.get("periods") or {}).get(period) or {}).items():
            if sd.get("over") and sd.get("under"):
                yield "over", ln, {"over": sd["over"], "under": sd["under"]}
                yield "under", ln, {"over": sd["over"], "under": sd["under"]}
    else:
        ps = (pin.get("pspreads") or {}).get(period) or {}
        for side, lines in ps.items():
            for ln, price in lines.items():
                other = "away" if side == "home" else "home"
                # фора зеркальна: home −0.5 парует с away +0.5
                mirror = f"{-float(ln):g}"
                op = ps.get(other, {}).get(mirror)
                if op:
                    yield side, ln, {side: price, other: op}


def _ru_prices(ru_odds: dict, market: str, side: str, point: str) -> dict:
    """Цены по конторам {pari/fonbet/marathon: кэф} — line-shopping.
    Конторы без рынка просто отсутствуют (прочерк, не ноль)."""
    from . import us_ru
    if market.startswith("team_totals"):
        team, ou = side.split("_", 1)
        who = "home" if team == "team1" else "away"
        key = ("team", who, ou, point) if market == "team_totals" else \
            ("pteam", _period_key(market), who, ou, point)
    elif market.startswith("totals"):
        key = ("ptot", _period_key(market), side, point)
    else:
        key = ("psp", _period_key(market), side, point)   # форы периодов есть у Пари
    out = {}
    for book, odds in ru_odds.items():
        x = us_ru._price(odds, key)
        if x:
            out[book] = x
    return out


def _ru_price(ru_odds: dict, market: str, side: str, point: str) -> Optional[float]:
    """Лучшая (максимальная) цена среди RU-контор."""
    p = _ru_prices(ru_odds, market, side, point)
    return max(p.values()) if p else None


def collect(v, sport: str, provider, event_id: str, db=None,
            now: Optional[datetime] = None, full: bool = False) -> List[dict]:
    """Дозапрос доп. рынков. NHL: ИТБ p1/p2 — все матчи всегда, тотал/фора p1 —
    все матчи в фикс 21:00 МСК (или при full=True — ручной override);
    NBA: тотал/фора h1 — все матчи в фикс/full; остальные рынки —
    премиум-кандидаты. Возвращает ноги с EV (по убыванию), пишет extra_lines."""
    from . import vbank
    from .value import remove_margin_shin
    if sport not in MARKETS or not event_id:
        return []
    now = now or datetime.now(timezone.utc)
    premium = _premium_leg(v)
    fixed = full or _fixed_run(now)   # full — ручной override (--extra-full)
    if sport == "football" and not premium:
        return []                     # футбол: только премиум-нога (~3 кредита/матч)
    if sport == "basketball" and not premium and not fixed:
        return []                     # NBA вне фикса: только премиум (экономия кредитов)
    markets = MARKETS[sport]
    if not premium:
        if sport == "hockey":
            # периодные ИТБ — все матчи NHL; тотал/фора p1 — только в фикс 21:00
            markets = ("team_totals_p1", "team_totals_p2", "totals_p1", "spreads_p1") \
                if fixed else ("team_totals_p1", "team_totals_p2")
        else:
            markets = ("totals_h1", "spreads_h1")   # фикс 21:00, все матчи NBA
    db = db if db is not None else vbank.connect()
    db.executescript(SCHEMA)
    cols = {r[1] for r in db.execute("PRAGMA table_info(extra_lines)")}
    for col in ("prices", "best_book"):        # миграция старых баз
        if col not in cols:
            db.execute(f"ALTER TABLE extra_lines ADD COLUMN {col} TEXT")
    db.commit()
    stamp = now.isoformat(timespec="seconds")
    g = v.game
    ru_odds = getattr(v, "ru_odds", None) or {}
    out: List[dict] = []
    skey = getattr(v, "sport_key", "") or SPORT_KEY[sport]
    for market in markets:
        try:
            data = provider.event_market(skey, event_id, market)
        except Exception:
            continue                    # рынок недоступен/ошибка — пропускаем
        pin = ((data or {}).get("per_book") or {}).get("pinnacle") or {}
        seen = set()
        for side, point, odds_pair in _pairs(pin, market):
            k = (side, point)
            if k in seen:
                continue
            seen.add(k)
            p = remove_margin_shin(odds_pair)
            pk = side.split("_")[-1] if market.startswith("team_totals") else side
            fair = p.get(pk)
            if fair is None:
                continue
            prices = _ru_prices(ru_odds, market, side, point)
            ru = max(prices.values()) if prices else None
            best_book = max(prices, key=prices.get) if prices else None
            ev = round(fair * ru - 1, 4) if ru else None
            db.execute(
                "INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, market, "
                "side, point, fair, ru, ev, home, away, start, prices, best_book) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sport, event_id, stamp, market, side, point, round(fair, 4), ru, ev,
                 g.home, g.away, g.start, json.dumps(prices), best_book))
            out.append({"market": market, "side": side, "point": point,
                        "label": _label(market, side, point, g.home, g.away, sport),
                        "fair": round(fair, 4), "ru": ru, "ev": ev,
                        "prices": prices, "best_book": best_book})
    try:   # rolling-форма по периодам + гейты: отдельная модельная оценка,
        from . import rolling_form   # fair/Shin и основной EV не трогаем
        rolling_form.annotate(out, db, g.home, g.away)
    except Exception as e:
        print(f"rolling: {e}")
    db.commit()
    out.sort(key=lambda r: -(r["ev"] if r["ev"] is not None else -9))
    return out


def for_match(db, home: str, away: str, limit: int = 4) -> dict:
    """Свежие доп. котировки матча для дашборда. Основная выдача — тот же
    фильтр, что у главных советов: коридор 1.2–1.8 и EV ≥ +1%. Периодные
    форы вне коридора — «экзотика/низкий лимит», в основную выдачу не идут."""
    empty = {"legs": [], "exotic": []}
    try:
        rows = db.execute(
            "SELECT * FROM extra_lines WHERE home=? AND away=? AND ru IS NOT NULL "
            "ORDER BY taken_at DESC, ev DESC", (home, away)).fetchall()
    except Exception:
        return empty
    seen, legs, exotic = set(), [], []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        prices = json.loads(r["prices"]) if r["prices"] else {}
        item = {"label": _label(r["market"], r["side"], r["point"], home, away,
                                r["sport"]),
                "market": r["market"], "price": r["ru"], "prob": r["fair"],
                "ev": r["ev"],
                "fair_pinnacle": round(1 / r["fair"], 2) if r["fair"] else None,
                "pari": prices.get("pari"), "fonbet": prices.get("fonbet"),
                "marathon": prices.get("marathon"),
                "best_book": r["best_book"], "best_price": r["ru"],
                "ev_by_best": r["ev"]}
        corridor = PRICE_LO <= r["ru"] <= PRICE_HI
        if r["market"].startswith("spreads") and not corridor:
            exotic.append(item)
            continue
        if corridor and r["ev"] is not None and r["ev"] >= MIN_EV:
            legs.append(item)
    legs.sort(key=lambda x: -x["ev"])
    return {"legs": legs[:limit], "exotic": exotic[:3]}
