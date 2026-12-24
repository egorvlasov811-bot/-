"""Универсальная воронка отбора (спека 24.12): тень → гейт → песок → стратегия.

funnel_stats считается по закрытым ногам советов (nhl/nba_picks с исходом и
известным closing-кэфом → CLV) за 30 дней, группа (sport, market, side):
n_closed, winrate=won/(won+lost), break_even=1/avg(price), avg CLV, avg model_ev.
Quarters NBA (totals_q1/spreads_q1) считаются отдельной группой из тени
extra_lines по счетам четвертей nba_results; CLV для них н/д (closing неизвестен).
Исход: +1 выигрыш, −1 проигрыш, 0 возврат (пропускаем).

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


QUARTER_MARKETS = ("totals_q1", "spreads_q1")


def _quarter_legs(db: sqlite3.Connection, day: str) -> List[dict]:
    """Закрытые quarters-ноги тени (extra_lines) по счетам четвертей nba_results.
    extra_lines.game_id — хэш Odds API → ESPN game_id через nba_snapshots
    (home/away+день; DISTINCT против фанаута снимков). CLV=None честно:
    extra_lines хранит только последнюю цену (UNIQUE по исходу), us_odds
    quarters не покрывает — closing для quarters неизвестен."""
    from . import basketball_journal as bj
    try:
        rows = db.execute(
            "SELECT e.market, e.side, e.point, e.ru, e.ev, r.* FROM extra_lines e "
            "JOIN (SELECT DISTINCT game_id, home, away, substr(start,1,10) d "
            "      FROM nba_snapshots) s "
            "  ON s.home=e.home AND s.away=e.away AND s.d=substr(e.start,1,10) "
            "JOIN nba_results r ON r.game_id=s.game_id "
            "WHERE e.sport='basketball' AND e.market IN ('totals_q1','spreads_q1') "
            "AND substr(e.start,1,10)=? AND r.p1_h IS NOT NULL", (day,)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        tp = tuple(r[c] for c in bj.QUARTER_COLS)
        o = bj.outcome(r["market"], r["side"], r["point"] or "",
                       r["hs"], r["as_"], team_periods=tp)
        if o is None or o == 0:
            continue
        out.append({"market": r["market"], "side": r["side"], "price": r["ru"],
                    "ev": r["ev"], "outcome": o, "clv": None})
    return out


def compute_funnel_stats(db: sqlite3.Connection, days: int = 30,
                         now: Optional[datetime] = None) -> int:
    """Агрегирует закрытые ноги за days дней в funnel_stats (upsert).
    Источники: settle_loop._graded_picks (outcome +1/−1, 0=возврат пропускаем;
    clv NOT NULL) и quarters-ноги тени extra_lines (_quarter_legs, clv=None).
    Возвращает число групп."""
    from . import settle_loop
    now = now or datetime.now(timezone.utc)
    groups: dict = {}

    def add(sport, leg):
        if leg["outcome"] not in (1, -1):
            return
        key = (sport, leg["market"], leg["side"])
        g = groups.setdefault(key, {"n": 0, "w": 0, "l": 0, "price": 0.0,
                                    "clv": 0.0, "clv_n": 0, "ev": 0.0})
        g["n"] += 1
        g["w"] += 1 if leg["outcome"] == 1 else 0
        g["l"] += 1 if leg["outcome"] == -1 else 0
        g["price"] += leg["price"] or 0.0
        if leg["clv"] is not None:
            g["clv"] += leg["clv"]
            g["clv_n"] += 1
        g["ev"] += leg["ev"] or 0.0

    for d in range(days):
        day = (now - timedelta(days=d)).date().isoformat()
        for sport in ("nhl", "nba"):
            try:
                legs = settle_loop._graded_picks(db, day, sport)
            except Exception:
                legs = []
            for leg in legs:
                if leg["clv"] is not None:
                    add(sport, leg)
        for leg in _quarter_legs(db, day):
            add("nba", leg)
    db.executescript(SCHEMA)
    ts = now.isoformat(timespec="seconds")
    for (sport, market, side), g in groups.items():
        dec = g["w"] + g["l"]
        wr = g["w"] / dec if dec else 0.0
        be = 1.0 / (g["price"] / g["n"]) if g["n"] and g["price"] else 0.0
        clv = g["clv"] / g["clv_n"] if g["clv_n"] else None
        db.execute(
            "INSERT INTO funnel_stats (sport, market, side, n_closed, winrate, "
            "break_even, clv, model_ev, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(sport, market, side) DO UPDATE SET n_closed=excluded.n_closed, "
            "winrate=excluded.winrate, break_even=excluded.break_even, clv=excluded.clv, "
            "model_ev=excluded.model_ev, updated_at=excluded.updated_at",
            (sport, market, side, g["n"], wr, be, clv, g["ev"] / g["n"], ts))
    db.commit()
    return len(groups)


def status(row) -> str:
    if row["n_closed"] < MIN_SAMPLE:
        return "insufficient"
    if row["winrate"] < row["break_even"]:
        return "toxic"
    if row["clv"] is not None and row["clv"] > 0:
        return "approved"
    return "watch"   # clv=None (quarters: closing неизвестен) — не approved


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
        clv = f"{r['clv']:+.1%}" if r["clv"] is not None else "н/д"
        lines.append(
            f"{mark} {r['sport']} {r['market']}/{r['side']}: n={r['n_closed']} "
            f"winrate {r['winrate']:.1%} vs break-even {r['break_even']:.1%}, "
            f"CLV {clv}, model_ev {r['model_ev']:+.1%} — {st}")
    return "\n".join(lines)
