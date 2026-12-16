"""Дополнительные рынки Pinnacle для премиум-кандидатов NHL/NBA.

Основной прогон тянет только h2h/totals/spreads. Здесь для матчей, где уже
есть премиум-нога (шанс ≥ PREMIUM_MIN_P по цене не ниже честного порога),
дозапрашиваются по одному матчу: инд. тоталы команд, периодные тоталы и
форы по периодам (NHL p1/p2, NBA h1/q1). Честная вероятность — Shin по
сырой линии Pinnacle; цена — Пари/Фонбет из уже полученного ru_odds
(периодные форы у Пари не предлагаются — остаются справкой без EV).
Только отображение и журнал extra_lines: ничего не ставит.
Кредиты: ~1 за рынок за матч (5 рынков × 1–3 матча в день).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

MARKETS = {"hockey": ("team_totals", "totals_p1", "totals_p2",
                      "spreads_p1", "spreads_p2"),
           "basketball": ("team_totals", "totals_h1", "totals_q1",
                          "spreads_h1", "spreads_q1")}
SPORT_KEY = {"hockey": "icehockey_nhl", "basketball": "basketball_nba"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS extra_lines (
  id INTEGER PRIMARY KEY, sport TEXT, game_id TEXT, taken_at TEXT,
  market TEXT, side TEXT, point TEXT, fair REAL, ru REAL, ev REAL,
  home TEXT, away TEXT, start TEXT,
  UNIQUE(sport, game_id, market, side, point)
);
"""

PERIOD_LABEL = {"1": "1-й период", "2": "2-й период", "3": "3-й период",
                "h1": "1-я половина", "h2": "2-я половина",
                "q1": "1-я четверть", "q2": "2-я четверть"}


def _premium_leg(v) -> bool:
    from . import vbank
    from .value import min_price
    return any(getattr(b, "ru", None) and b.prob >= vbank.PREMIUM_MIN_P
               and b.ru >= min_price(b.prob) for b in v.bets)


def _period_key(market: str) -> str:
    """totals_p1 → «1» (ключ периодов в линиях), totals_h1 → «h1»."""
    p = market.split("_", 1)[1]
    return {"p1": "1", "p2": "2", "p3": "3"}.get(p, p)


def _label(market: str, side: str, point: str, home: str, away: str) -> str:
    if market == "team_totals":
        team, ou = side.split("_", 1)
        who = home if team == "team1" else away
        return f"{'ИТБ' if ou == 'over' else 'ИТМ'} {who} {point}"
    period = _period_key(market)
    pl = PERIOD_LABEL.get(period, period)
    if market.startswith("totals"):
        return f"{'ТБ' if side == 'over' else 'ТМ'} {point} ({pl})"
    who = home if side == "home" else away
    return f"Фора {who} {float(point):+g} ({pl})"


def _pairs(pin: dict, market: str):
    """Бинарные пары сырой линии Pinnacle: (side, point, {over/home: k, …})."""
    if market == "team_totals":
        for team in ("team1", "team2"):
            for ln, sd in (pin.get(team) or {}).items():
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


def _ru_price(ru_odds: dict, market: str, side: str, point: str) -> Optional[float]:
    """Лучшая цена Пари/Фонбет по доп. рынку (формат us_ru)."""
    from . import us_ru
    if market == "team_totals":
        team, ou = side.split("_", 1)
        key = ("team", "home" if team == "team1" else "away", ou, point)
    elif market.startswith("totals"):
        key = ("ptot", _period_key(market), side, point)
    else:
        return None                     # периодных фор у Пари нет
    best = None
    for odds in ru_odds.values():
        x = us_ru._price(odds, key)
        if x and (best is None or x > best):
            best = x
    return best


def collect(v, sport: str, provider, event_id: str, db=None,
            now: Optional[datetime] = None) -> List[dict]:
    """Дозапрос доп. рынков для премиум-кандидата. Без премиум-ноги не тратит
    кредиты. Возвращает ноги с EV (по убыванию), пишет extra_lines."""
    from . import vbank
    from .value import remove_margin_shin
    if sport not in MARKETS or not event_id or not _premium_leg(v):
        return []
    db = db if db is not None else vbank.connect()
    db.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    g = v.game
    ru_odds = getattr(v, "ru_odds", None) or {}
    out: List[dict] = []
    for market in MARKETS[sport]:
        try:
            data = provider.event_market(SPORT_KEY[sport], event_id, market)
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
            pk = side.split("_")[-1] if market == "team_totals" else side
            fair = p.get(pk)
            if fair is None:
                continue
            ru = _ru_price(ru_odds, market, side, point)
            ev = round(fair * ru - 1, 4) if ru else None
            db.execute(
                "INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, market, "
                "side, point, fair, ru, ev, home, away, start) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (sport, event_id, stamp, market, side, point, round(fair, 4), ru, ev,
                 g.home, g.away, g.start))
            out.append({"market": market, "side": side, "point": point,
                        "label": _label(market, side, point, g.home, g.away),
                        "fair": round(fair, 4), "ru": ru, "ev": ev})
    db.commit()
    out.sort(key=lambda r: -(r["ev"] if r["ev"] is not None else -9))
    return out


def for_match(db, home: str, away: str, limit: int = 4) -> List[dict]:
    """Свежие доп. котировки матча для дашборда (только с ценой Пари и EV)."""
    try:
        rows = db.execute(
            "SELECT * FROM extra_lines WHERE home=? AND away=? AND ru IS NOT NULL "
            "ORDER BY taken_at DESC, ev DESC", (home, away)).fetchall()
    except Exception:
        return []
    seen, out = set(), []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        out.append({"label": _label(r["market"], r["side"], r["point"], home, away),
                    "market": r["market"], "price": r["ru"], "prob": r["fair"],
                    "ev": r["ev"]})
        if len(out) >= limit:
            break
    return out
