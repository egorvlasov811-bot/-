"""Универсальная воронка отбора (спека 24.12): тень → гейт → песок → стратегия.

funnel_stats считается по закрытым ногам советов (nhl/nba_picks с исходом и
известным closing-кэфом → CLV) за 30 дней, группа (sport, market, side):
n_closed, winrate=won/(won+lost), break_even=1/avg(price), avg CLV, avg model_ev.

ГЕЙТ (применяется к decide/песочнице; premium_decide НЕ трогается):
  n_closed < MIN_SAMPLE(30)      → 'insufficient' — НЕ гейтит (аналитика);
  n>=30 и winrate < break_even   → 'toxic' — гейтит (used=0, в песок не идёт);
  n>=30 и winrate>=break_even и clv>0 → 'approved';
  иначе (winrate>=break_even, clv<=0) → 'watch' — НЕ гейтит.
Порог 30 един для всех спортов: защищает NHL от внезапного гейтинга на малой
выборке; NBA ML (81 закрытый, winrate 60.5% < break_even 65.4%) → toxic.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MIN_SAMPLE = 30
SPORT_CANON = {"hockey": "nhl", "nhl": "nhl",
               "basketball": "nba", "nba": "nba"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS funnel_stats (
  sport TEXT, market TEXT, side TEXT,
  n_closed INTEGER, winrate REAL, break_even REAL, clv REAL, model_ev REAL,
  updated_at TEXT,
  PRIMARY KEY (sport, market, side)
);
"""


def canon(sport: str) -> str:
    return SPORT_CANON.get((sport or "").lower(), (sport or "").lower())


def compute_funnel_stats(db: sqlite3.Connection, days: int = 30,
                         now: Optional[datetime] = None) -> int:
    """Агрегирует закрытые ноги советов за days дней в funnel_stats (upsert).
    Источник — settle_loop._graded_picks: outcome IN (0,1) и clv NOT NULL
    (closing известен). Возвращает число групп."""
    from . import settle_loop
    now = now or datetime.now(timezone.utc)
    groups: dict = {}
    for d in range(days):
        day = (now - timedelta(days=d)).date().isoformat()
        for sport in ("nhl", "nba"):
            try:
                legs = settle_loop._graded_picks(db, day, sport)
            except Exception:
                continue
            for leg in legs:
                if leg["outcome"] not in (0, 1) or leg["clv"] is None:
                    continue
                key = (sport, leg["market"], leg["side"])
                g = groups.setdefault(key, {"n": 0, "w": 0, "l": 0,
                                            "price": 0.0, "clv": 0.0, "ev": 0.0})
                g["n"] += 1
                g["w"] += 1 if leg["outcome"] == 1 else 0
                g["l"] += 1 if leg["outcome"] == 0 else 0
                g["price"] += leg["price"] or 0.0
                g["clv"] += leg["clv"]
                g["ev"] += leg["ev"] or 0.0
    db.executescript(SCHEMA)
    ts = now.isoformat(timespec="seconds")
    for (sport, market, side), g in groups.items():
        dec = g["w"] + g["l"]
        wr = g["w"] / dec if dec else 0.0
        be = 1.0 / (g["price"] / g["n"]) if g["n"] and g["price"] else 0.0
        db.execute(
            "INSERT INTO funnel_stats (sport, market, side, n_closed, winrate, "
            "break_even, clv, model_ev, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(sport, market, side) DO UPDATE SET n_closed=excluded.n_closed, "
            "winrate=excluded.winrate, break_even=excluded.break_even, clv=excluded.clv, "
            "model_ev=excluded.model_ev, updated_at=excluded.updated_at",
            (sport, market, side, g["n"], wr, be, g["clv"] / g["n"],
             g["ev"] / g["n"], ts))
    db.commit()
    return len(groups)


def status(row) -> str:
    if row["n_closed"] < MIN_SAMPLE:
        return "insufficient"
    if row["winrate"] < row["break_even"]:
        return "toxic"
    if row["clv"] > 0:
        return "approved"
    return "watch"


def get(db: sqlite3.Connection, sport: str, market: str, side: str):
    try:
        return db.execute("SELECT * FROM funnel_stats WHERE sport=? AND market=? "
                          "AND side=?", (canon(sport), market, side)).fetchone()
    except sqlite3.Error:
        return None


def gate_block(db: sqlite3.Connection, sport: str, market: str, side: str) -> bool:
    """True только для 'toxic' (n>=30 и winrate<break_even). insufficient/
    approved/watch не гейтят."""
    row = get(db, sport, market, side)
    return bool(row) and status(row) == "toxic"


def all_rows(db: sqlite3.Connection) -> List[dict]:
    try:
        return [dict(r) for r in db.execute(
            "SELECT * FROM funnel_stats ORDER BY sport, market, side")]
    except sqlite3.Error:
        return []


def render_funnel(rows: List[dict]) -> str:
    lines = ["🧪 Воронка отбора (тень → гейт → песок → стратегия), порог n≥%d:"
             % MIN_SAMPLE]
    if not rows:
        lines.append("• статистики пока нет")
        return "\n".join(lines)
    for r in rows:
        st = status(r)
        mark = {"approved": "✅", "toxic": "⛔", "insufficient": "⏳",
                "watch": "👁️"}[st]
        lines.append(
            f"{mark} {r['sport']} {r['market']}/{r['side']}: n={r['n_closed']} "
            f"winrate {r['winrate']:.1%} vs break-even {r['break_even']:.1%}, "
            f"CLV {r['clv']:+.1%}, model_ev {r['model_ev']:+.1%} — {st}")
    return "\n".join(lines)
