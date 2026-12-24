"""Цены us-контор The Odds API (regions=us) — справочный best_price.

Запрос ТОЛЬКО в фикс-снимке 21:00 МСК (±30 мин): h2h,totals,spreads × us =
3 кредита/прогон (~90/мес); часовые снимки и web us-запросов не делают
(правило кредитной экономии). Цены лежат в us_odds; best_price в
vbank_cands и строка отчёта «@X (БК) vs @Y (Пари)» строятся из сохранённых
строк, без новых запросов. Только отображение: гейты отбора и EV считают
цену Пари (src='ru'), us-колонка в расчёт не входит.

bulk /odds не поддерживает team_totals/периодные рынки (422, проверено
17.12) — us-цены есть только на исход, тотал и фору полного матча.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS us_odds (
  sport TEXT, home TEXT, away TEXT, start TEXT,
  market TEXT, side TEXT, point TEXT, book TEXT, price REAL, taken_at TEXT,
  PRIMARY KEY (sport, home, away, market, side, point, book, taken_at)
);
"""

SPORTS = {"nhl": "icehockey_nhl", "nba": "basketball_nba"}
MARKETS = "h2h,totals,spreads"
_SPORT_ALIAS = {"hockey": "nhl", "basketball": "nba"}
DEDUP_MIN = 60      # один us-запрос на фикс-прогон, даже если снимков два


def _rows(engine: dict):
    """Кэфы конторы в формате движка → (market, side, point, price)."""
    for side, price in (engine.get("ml") or {}).items():
        yield "ml", side, "", price
    for line, ou in (engine.get("totals") or {}).items():
        for side, price in ou.items():
            yield "totals", side, line, price
    for side, lines in (engine.get("spreads") or {}).items():
        for line, price in lines.items():
            yield "spreads", side, line, price


def collect(db: sqlite3.Connection, now: Optional[datetime] = None,
            provider=None) -> int:
    """Сохраняет цены us-БК в фикс-прогоне; вне окна — 0 без запросов.
    Сбой API по спорту не ломает снимок. Возвращает число строк."""
    from . import extra_markets
    from .data.oddsapi import OddsApiProvider, _collect
    now = now or datetime.now(timezone.utc)
    if not extra_markets._fixed_run(now):
        return 0
    db.executescript(SCHEMA)
    try:   # оба снимка (NHL и NBA) в фикс-окне не должны удваивать запрос
        if db.execute("SELECT 1 FROM us_odds WHERE taken_at>=? LIMIT 1",
                      ((now - timedelta(minutes=DEDUP_MIN)).isoformat(),)).fetchone():
            return 0
    except sqlite3.Error:
        pass
    if provider is None:
        provider = OddsApiProvider(regions="us")
    n = 0
    for sport, key in SPORTS.items():
        try:
            events = provider.raw_events(key, markets=MARKETS)
        except Exception as e:
            print(f"us_odds {sport}: {type(e).__name__}: {e}")
            continue
        for ev in events:
            home, away = ev.get("home_team"), ev.get("away_team")
            for bm in ev.get("bookmakers", []):
                book = bm.get("key")
                if not book:
                    continue
                for market, side, point, price in _rows(_collect(ev, book)):
                    db.execute(
                        "INSERT OR REPLACE INTO us_odds (sport, home, away, start, "
                        "market, side, point, book, price, taken_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (sport, home, away, ev.get("commence_time", ""),
                         market, side, point, book, price, now.isoformat()))
                    n += 1
    db.commit()
    return n


def best_for(db: sqlite3.Connection, sport: str, home: str, away: str,
             market: str, side: str, point: str = "") -> Optional[dict]:
    """{bookmaker, price} лучшей us-цены исхода из последнего сохранённого
    прогона; нет строк/таблицы → None. Только чтение, 0 API."""
    sport = (sport or "").lower()   # real_bets хранит 'NHL', журнал — 'nhl'
    sport = _SPORT_ALIAS.get(sport, sport)
    try:
        r = db.execute(
            "SELECT book, price FROM us_odds WHERE sport=? AND home=? AND away=? "
            "AND market=? AND side=? AND point=? AND taken_at=(SELECT MAX(taken_at) "
            "FROM us_odds WHERE sport=? AND home=? AND away=?) "
            "ORDER BY price DESC LIMIT 1",
            (sport, home, away, market, side, point, sport, home, away)).fetchone()
    except sqlite3.Error:
        return None
    return {"bookmaker": r["book"], "price": r["price"]} if r else None


def _leg_us(market, side, point):
    """Код ноги → us-исход: только ml и тотал полного матча. Рег-тоталы/
    форы/ИТБ не покрываются: основное время ≠ полный матч, ИТБ нет в bulk."""
    if market == "ml" and side in ("home", "away"):
        return "ml", side, ""
    if market == "totals" and side in ("over", "under") and point is not None:
        ln = f"{float(point):g}"
        if "." not in ln:
            ln += ".0"
        return "totals", side, ln
    return None


def best_for_leg(db: sqlite3.Connection, sport: str, home: str, away: str,
                 market: Optional[str], side: Optional[str],
                 point=None) -> Optional[dict]:
    us = _leg_us(market, side, point)
    return best_for(db, sport, home, away, *us) if us else None


def closing_for(db: sqlite3.Connection, sport: str, home: str, away: str,
                market: str, side: str, point: str = "",
                day: Optional[str] = None) -> Optional[dict]:
    """Closing-кэф: последняя us-цена ДО старта матча (taken_at < start).
    day='YYYY-MM-DD' ограничивает строки тем же матчем (иначе у двух матчей
    одних команд более поздний матч перекрывал бы closing раннего).
    В отличие от best_for (максимум за прогон) годится для CLV."""
    sport = (sport or "").lower()
    sport = _SPORT_ALIAS.get(sport, sport)
    q = ("SELECT book, price FROM us_odds WHERE sport=? AND home=? AND away=? "
         "AND market=? AND side=? AND point=? AND taken_at < start")
    params: list = [sport, home, away, market, side, point]
    if day:
        q += " AND substr(start,1,10)=?"
        params.append(day)
    try:
        r = db.execute(q + " ORDER BY taken_at DESC LIMIT 1", params).fetchone()
    except sqlite3.Error:
        return None
    return {"bookmaker": r["book"], "price": r["price"]} if r else None


def closing_for_leg(db: sqlite3.Connection, sport: str, home: str, away: str,
                    market: Optional[str], side: Optional[str],
                    point=None, day: Optional[str] = None) -> Optional[dict]:
    """Closing для ml/тоталов/фор полного матча (форы us пишет, bulk их даёт)."""
    if market == "spreads" and side in ("home", "away") and point is not None:
        return closing_for(db, sport, home, away, "spreads", side, str(point), day)
    us = _leg_us(market, side, point)
    return closing_for(db, sport, home, away, *us, day) if us else None


ANOMALY_DEV = 0.02   # Пари отклоняется от консенсуса us больше чем на 2%


def consensus_price(db: sqlite3.Connection, sport: str, home: str, away: str,
                    market: str, side: str, point: str = "") -> Optional[dict]:
    """{avg, min, max, books} us-цен исхода последнего прогона (спека 22.12);
    нет строк → None. Среднее по конторам, не медиана."""
    sport = (sport or "").lower()
    sport = _SPORT_ALIAS.get(sport, sport)
    try:
        rows = db.execute(
            "SELECT price FROM us_odds WHERE sport=? AND home=? AND away=? "
            "AND market=? AND side=? AND point=? AND taken_at=(SELECT MAX(taken_at) "
            "FROM us_odds WHERE sport=? AND home=? AND away=?)",
            (sport, home, away, market, side, point, sport, home, away)).fetchall()
    except sqlite3.Error:
        return None
    prices = [r["price"] for r in rows if r["price"]]
    if not prices:
        return None
    return {"avg": sum(prices) / len(prices), "min": min(prices),
            "max": max(prices), "books": len(prices)}


def check_anomaly(pari_price: Optional[float], consensus: Optional[dict]) -> bool:
    """Пари отклоняется от среднего кэфа 3+ БК больше чем на ANOMALY_DEV."""
    if (not consensus or not pari_price or not consensus.get("avg")
            or consensus.get("books", 0) < 3):
        return False
    return abs(pari_price / consensus["avg"] - 1) > ANOMALY_DEV


def consensus_for_leg(db: sqlite3.Connection, sport: str, home: str, away: str,
                      market: Optional[str], side: Optional[str],
                      point=None) -> Optional[dict]:
    us = _leg_us(market, side, point)
    return consensus_price(db, sport, home, away, *us) if us else None


def anomaly_for_leg(db: sqlite3.Connection, sport: str, home: str, away: str,
                    market: Optional[str], side: Optional[str], point,
                    pari: Optional[float]) -> Optional[dict]:
    """Флаг anomaly (спека 22.12, только отображение): Пари отклоняется от
    среднего us-цен 3+ БК > ANOMALY_DEV. EV/гейты/стейки не меняются."""
    c = consensus_for_leg(db, sport, home, away, market, side, point)
    if not c or not pari or not c["avg"]:
        return None
    dev = pari / c["avg"] - 1
    return {"consensus": c["avg"], "n": c["books"], "dev": dev,
            "anomaly": check_anomaly(pari, c)}
