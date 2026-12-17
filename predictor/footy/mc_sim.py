"""Монте-Карло банка: выживаемость когорт по фактическим данным БД.

Вход — когорты (winrate, средний кэф, доля банка на ставку) из real_bets
(клон stats/clv-report) или ног песочницы/банка (vbank), стартовый банк и
число ставок N. Симуляция RUNS прогонов: каждая ставка — Bernoulli(winrate),
выигрыш +stake·(кэф−1), проигрыш −stake. Ставка флэт от стартового банка
(как value-контур). Метрики: P(разорение) (банк ниже мин. ставки 100₽),
медиана и 5/95 перцентили итога, средняя и максимальная просадка (пик→дно),
доля прогонов в плюсе. Опция daily-stop: 2 луза подряд — пропуск оставшихся
ставок дня. Только чтение БД, 0 запросов к API, ничего не ставит.
"""
from __future__ import annotations

import random
import time
from typing import List, Optional

RUNS = 10000
BETS_PER_DAY = 5          # для дневного стопа: столько ставок в день
MIN_STAKE = 100.0         # минимальная ставка проекта — порог разорения
_CACHE: dict = {"ts": 0.0, "data": None}
CACHE_TTL = 3600


def simulate(winrate: float, odds: float, stake_pct: float, bank: float,
             n_bets: int, runs: int = RUNS, daily_stop: bool = False,
             bets_per_day: int = BETS_PER_DAY, seed: Optional[int] = None) -> dict:
    rng = random.Random(seed)
    stake = bank * stake_pct
    finals, dds = [], []
    ruined = plus = 0
    for _ in range(runs):
        b = peak = bank
        dd_max = 0.0
        losses = 0
        stopped = False
        for i in range(n_bets):
            if daily_stop and i % bets_per_day == 0:
                losses, stopped = 0, False      # новый день
            if stopped:
                continue
            if b < max(MIN_STAKE, stake):
                ruined += 1
                break
            if rng.random() < winrate:
                b += stake * (odds - 1)
                losses = 0
            else:
                b -= stake
                losses += 1
                if daily_stop and losses >= 2:
                    stopped = True
            if b > peak:
                peak = b
            dd = (peak - b) / peak if peak > 0 else 0.0
            if dd > dd_max:
                dd_max = dd
        else:
            if b < max(MIN_STAKE, stake):
                ruined += 1
        finals.append(b)
        dds.append(dd_max)
        if b > bank:
            plus += 1
    finals.sort()
    pct = lambda q: finals[min(len(finals) - 1, int(q * len(finals)))]
    return {"runs": runs, "n_bets": n_bets, "ruin": ruined / runs,
            "median": pct(0.5), "p5": pct(0.05), "p95": pct(0.95),
            "avg_dd": sum(dds) / runs, "max_dd": max(dds),
            "plus": plus / runs}


def cohorts(db, source: str = "real", days: int = 0,
            now=None) -> List[dict]:
    """Когорты для симуляции: label, winrate, средний кэф, доля банка/ставку."""
    out: List[dict] = []
    if source == "vbank":
        from . import vbank
        bank = vbank.state(db)["bank"] or 1.0
        rows = db.execute(
            "SELECT p.grp, p.result, p.price, COALESCE(p.stake, c.stake) AS stake "
            "FROM picks p JOIN coupons c ON c.id = p.coupon_id "
            "WHERE p.source IN ('bank','sandbox') AND p.result IN (0, 0.5, 1) "
            "AND p.price IS NOT NULL").fetchall()
        buckets: dict = {}
        for r in rows:
            g = buckets.setdefault(r["grp"] or "?", {"n": 0, "w": 0.0,
                                                    "prices": [], "stakes": []})
            g["n"] += 1
            g["w"] += 1.0 if r["result"] == 1 else 0.5 if r["result"] == 0.5 else 0.0
            g["prices"].append(r["price"])
            g["stakes"].append((r["stake"] or 0) / bank)
        for label, g in sorted(buckets.items()):
            dec = g["n"]
            out.append({"label": f"vbank {label}", "n": dec,
                        "winrate": g["w"] / dec,
                        "odds": sum(g["prices"]) / len(g["prices"]),
                        "stake_pct": sum(g["stakes"]) / len(g["stakes"])})
        return out
    from . import real_bets as rb
    rep = rb.stats(db, days=days, now=now)
    for c in rep["cohorts"]:
        if not c["n"] or c["win_rate"] is None or not c["avg_odds"]:
            continue
        out.append({"label": c["label"], "n": c["n"], "winrate": c["win_rate"],
                    "odds": c["avg_odds"],
                    "stake_pct": (c["staked_pct"] / c["n"]) if c["n"] else 0.0})
    return out


def run(db, bank: float = 20000.0, days: int = 200, source: str = "real",
        cohort: Optional[str] = None, runs: int = RUNS, daily_stop: bool = False,
        seed: Optional[int] = None, now=None) -> List[dict]:
    n_bets = days * BETS_PER_DAY
    rows = []
    for c in cohorts(db, source=source, days=0, now=now):
        if cohort and cohort.lower() not in c["label"].lower():
            continue
        if c["stake_pct"] <= 0:
            continue
        sim = simulate(c["winrate"], c["odds"], c["stake_pct"], bank, n_bets,
                       runs=runs, daily_stop=daily_stop, seed=seed)
        rows.append({**c, "bank": bank, "days": days, "daily_stop": daily_stop, **sim})
    return rows


def render(rows: List[dict], bank: float) -> str:
    if not rows:
        return "🎲 Монте-Карло: когорт с рассчитанными ставками пока нет."
    lines = [f"🎲 МОНТЕ-КАРЛО БАНКА (старт {bank:,.0f}₽, "
             f"{rows[0]['days']} дн. × {BETS_PER_DAY} ставок, "
             f"{rows[0]['runs']} прогонов{', дневной стоп' if rows[0]['daily_stop'] else ''})",
             f"{'когорта':32} | P(разорение) | медиана банка | макс.просадка | % в плюсе"]
    for r in rows:
        lines.append(f"{r['label'][:32]:32} | {r['ruin'] * 100:11.2f}% | "
                     f"{r['median']:13,.0f}₽ | {r['max_dd'] * 100:12.1f}% | "
                     f"{r['plus'] * 100:8.1f}%")
        lines.append(f"{'':32}   5/95 перцентили: {r['p5']:,.0f} / {r['p95']:,.0f}₽ · "
                     f"средняя просадка {r['avg_dd'] * 100:.1f}% · "
                     f"winrate {r['winrate'] * 100:.1f}% @ {r['odds']:.2f} · n={r['n']}")
    lines.append("Разорение = банк ниже мин. ставки 100₽. Ставка флэт от стартового "
                 "банка. Это симуляция по прошлым когортам, не гарантия и не автоставка.")
    return "\n".join(lines)


def summary(db, bank: float = 20000.0, days: int = 90, runs: int = 2000,
            now=None) -> dict:
    """Блок дашборда «Симуляция выживаемости» (кэш 1 ч, только БД).
    Когорты real_bets; пока их нет — fallback на ноги песочницы/банка."""
    if _CACHE["data"] is not None and time.time() - _CACHE["ts"] < CACHE_TTL:
        return _CACHE["data"]
    source = "real"
    rows = run(db, bank=bank, days=days, runs=runs, seed=42, now=now)
    if not rows:
        source = "vbank"
        rows = run(db, bank=bank, days=days, source="vbank", runs=runs, seed=42, now=now)
    data = {"bank": bank, "days": days, "runs": runs, "source": source, "rows": rows}
    _CACHE.update(ts=time.time(), data=data)
    return data
