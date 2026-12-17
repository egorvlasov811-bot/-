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
             bets_per_day: int = BETS_PER_DAY, seed: Optional[int] = None,
             wins: Optional[int] = None, losses: Optional[int] = None) -> dict:
    """Если заданы wins/losses когорты — winrate КАЖДОГО прогона берётся из
    Beta-апостериора Beta(wins+1, losses+1) (бутстрап неопределённости),
    а не константа; P(разорение) возвращается точкой и диапазоном [p10..p90]
    по батчам прогонов. Без wins/losses — точечный winrate (legacy)."""
    rng = random.Random(seed)
    stake = bank * stake_pct
    bootstrap = wins is not None and losses is not None
    ba, bb = (wins + 1, losses + 1) if bootstrap else (1, 1)
    finals, dds, ruin_flags = [], [], []
    plus = 0
    for _ in range(runs):
        p = rng.betavariate(ba, bb) if bootstrap else winrate
        b = peak = bank
        dd_max = 0.0
        cons_losses = 0
        stopped = False
        ruined_run = False
        for i in range(n_bets):
            if daily_stop and i % bets_per_day == 0:
                cons_losses, stopped = 0, False      # новый день
            if stopped:
                continue
            if b < max(MIN_STAKE, stake):
                ruined_run = True
                break
            if rng.random() < p:
                b += stake * (odds - 1)
                cons_losses = 0
            else:
                b -= stake
                cons_losses += 1
                if daily_stop and cons_losses >= 2:
                    stopped = True
            if b > peak:
                peak = b
            dd = (peak - b) / peak if peak > 0 else 0.0
            if dd > dd_max:
                dd_max = dd
        else:
            if b < max(MIN_STAKE, stake):
                ruined_run = True
        finals.append(b)
        dds.append(dd_max)
        ruin_flags.append(1 if ruined_run else 0)
        if b > bank:
            plus += 1
    finals.sort()
    pct = lambda q: finals[min(len(finals) - 1, int(q * len(finals)))]
    size = max(1, runs // 20)                 # батчи → интервал P(разорения)
    rates = sorted(sum(ruin_flags[i:i + size]) / len(ruin_flags[i:i + size])
                   for i in range(0, runs, size))
    bp = lambda q: rates[min(len(rates) - 1, int(q * len(rates)))]
    return {"runs": runs, "n_bets": n_bets, "ruin": sum(ruin_flags) / runs,
            "ruin_p10": bp(0.1), "ruin_p90": bp(0.9),
            "median": pct(0.5), "p5": pct(0.05), "p95": pct(0.95),
            "avg_dd": sum(dds) / runs, "max_dd": max(dds),
            "plus": plus / runs}


def cohorts(db, source: str = "real", days: int = 0,
            now=None) -> List[dict]:
    """Когорты для симуляции: label, winrate, средний кэф, доля банка/ставку."""
    out: List[dict] = []
    if source == "vbank":
        from . import vbank
        from .labels import market_ru
        bank = vbank.state(db)["bank"] or 1.0
        rows = db.execute(
            "SELECT p.grp, p.result, p.price, COALESCE(p.stake, c.stake) AS stake "
            "FROM picks p JOIN coupons c ON c.id = p.coupon_id "
            "WHERE p.source IN ('bank','sandbox') AND p.result IN (0, 0.5, 1) "
            "AND p.price IS NOT NULL").fetchall()
        buckets: dict = {}
        for r in rows:
            g = buckets.setdefault(r["grp"] or "?", {"n": 0, "w": 0.0, "wins": 0,
                                                    "losses": 0,
                                                    "prices": [], "stakes": []})
            g["n"] += 1
            g["w"] += 1.0 if r["result"] == 1 else 0.5 if r["result"] == 0.5 else 0.0
            g["wins"] += 1 if r["result"] == 1 else 0
            g["losses"] += 1 if r["result"] == 0 else 0
            g["prices"].append(r["price"])
            g["stakes"].append((r["stake"] or 0) / bank)
        for label, g in sorted(buckets.items()):
            dec = g["n"]
            out.append({"key": label, "label": market_ru(label),
                        "n": dec, "wins": g["wins"], "losses": g["losses"],
                        "winrate": g["w"] / dec,
                        "odds": sum(g["prices"]) / len(g["prices"]),
                        "stake_pct": sum(g["stakes"]) / len(g["stakes"])})
        return out
    from . import real_bets as rb
    rep = rb.stats(db, days=days, now=now)
    for c in rep["cohorts"]:
        if not c["n"] or c["win_rate"] is None or not c["avg_odds"]:
            continue
        out.append({"key": c["market"], "label": c["label"], "n": c["n"],
                    "wins": c["won"], "losses": c["n"] - c["won"],
                    "winrate": c["win_rate"], "odds": c["avg_odds"],
                    "stake_pct": (c["staked_pct"] / c["n"]) if c["n"] else 0.0})
    return out


def run(db, bank: float = 20000.0, days: int = 200, source: str = "real",
        cohort: Optional[str] = None, runs: int = RUNS, daily_stop: bool = False,
        seed: Optional[int] = None, now=None) -> List[dict]:
    n_bets = days * BETS_PER_DAY
    rows = []
    for c in cohorts(db, source=source, days=0, now=now):
        if cohort and cohort.lower() not in c["label"].lower() \
                and cohort.lower() not in str(c.get("key", "")).lower():
            continue
        if c["stake_pct"] <= 0:
            continue
        sim = simulate(c["winrate"], c["odds"], c["stake_pct"], bank, n_bets,
                       runs=runs, daily_stop=daily_stop, seed=seed,
                       wins=c.get("wins"), losses=c.get("losses"))
        rows.append({**c, "bank": bank, "days": days, "daily_stop": daily_stop, **sim})
    return rows


LOW_N = 100
SOURCE_NOTE = ("источник winrate — ПЕСОЧНИЦА (модельные ставки), не реальные деньги; "
               "реальных ставок N={real_n}. Цифры иллюстрируют дисперсию, "
               "а не доказывают edge")


def render(rows: List[dict], bank: float, real_n: Optional[int] = None,
           source: str = "real") -> str:
    if not rows:
        return "🎲 Монте-Карло: когорт с рассчитанными ставками пока нет."
    src = "ПЕСОЧНИЦА (модельные ставки)" if source != "real" else "real_bets"
    lines = [f"🎲 МОНТЕ-КАРЛО БАНКА (старт {bank:,.0f}₽, "
             f"{rows[0]['days']} дн. × {BETS_PER_DAY} ставок, "
             f"{rows[0]['runs']} прогонов{', дневной стоп' if rows[0]['daily_stop'] else ''})",
             f"⚠️ {SOURCE_NOTE.format(real_n=real_n if real_n is not None else '—')} "
             f"(источник когорт: {src})",
             f"{'когорта':28} | {'n':>4} | P(разорение) [p10..p90] | медиана банка | "
             f"макс.просадка | % в плюсе"]
    for r in rows:
        lines.append(f"{r['label'][:28]:28} | {r['n']:4} | "
                     f"{r['ruin'] * 100:5.1f}% [{r['ruin_p10'] * 100:.1f}.."
                     f"{r['ruin_p90'] * 100:.1f}] | "
                     f"{r['median']:11,.0f}₽ | {r['max_dd'] * 100:11.1f}% | "
                     f"{r['plus'] * 100:7.1f}%")
        if r["n"] < LOW_N:
            lines.append(f"{'':28}   ⚠️ мало данных — не для решений, только наблюдение")
        lines.append(f"{'':28}   5/95 перцентили: {r['p5']:,.0f} / {r['p95']:,.0f}₽ · "
                     f"средняя просадка {r['avg_dd'] * 100:.1f}% · "
                     f"winrate {r['winrate'] * 100:.1f}% @ {r['odds']:.2f} · "
                     f"Beta({r.get('wins', 0) + 1},{r.get('losses', 0) + 1})")
    lines.append("Разорение = банк ниже мин. ставки 100₽. Ставка флэт от стартового "
                 "банка. winrate каждого прогона — из Beta-апостериора когорты "
                 "(бутстрап неопределённости). Не гарантия и не автоставка.")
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
    try:
        real_n = db.execute("SELECT COUNT(*) FROM real_bets").fetchone()[0]
    except Exception:
        real_n = 0
    data = {"bank": bank, "days": days, "runs": runs, "source": source,
            "real_n": real_n,
            "source_note": SOURCE_NOTE.format(real_n=real_n), "rows": rows}
    _CACHE.update(ts=time.time(), data=data)
    return data
