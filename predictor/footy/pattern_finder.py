"""Поиск закономерностей: residuals (факт − модель) по когортам real_bets.

Когорта = спорт × рынок × диапазон кэфа. Значимость только при n ≥ 30
(иначе «недостаточно данных») и |residual| ≥ 2 п.п. Пример вывода:
«Когорта ИТБ NHL 1.5–1.8: фактический winrate 72%, модель 67% →
недооценка на 5 п.п.». Только чтение — ничего не меняет и не ставит.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MIN_N = 30
MIN_RESIDUAL = 0.02
MARKET_RU = {"ml": "ML", "totals": "Тотал", "team": "ИТБ", "spreads": "Фора"}


def find(db, days: int = 90, limit: int = 100,
         now: Optional[datetime] = None) -> List[dict]:
    from .real_bets import odds_bucket
    now = now or datetime.now(timezone.utc)
    q = ("SELECT * FROM real_bets WHERE actual_result IN ('won','lost') "
         "AND fair_prob IS NOT NULL")
    params: list = []
    if days and days > 0:
        q += " AND date >= ?"
        params.append((now - timedelta(days=days)).date().isoformat())
    q += " ORDER BY date DESC, id DESC LIMIT ?"
    params.append(limit)
    try:
        rows = db.execute(q, params).fetchall()
    except sqlite3.OperationalError:
        return []
    buckets: dict = {}
    for r in rows:
        buckets.setdefault((r["sport"], r["market"], odds_bucket(r["odds"])),
                           []).append(r)
    out = []
    for (sport, market, bucket), rs in sorted(buckets.items()):
        n = len(rs)
        winrate = sum(1 for r in rs if r["actual_result"] == "won") / n
        model = sum(r["fair_prob"] for r in rs) / n
        residual = winrate - model
        label = f"{MARKET_RU.get(market, market)} {sport} {bucket}"
        if n < MIN_N:
            out.append({"cohort": label, "n": n, "significant": False,
                        "note": f"недостаточно данных (n={n} < {MIN_N})"})
            continue
        significant = abs(residual) >= MIN_RESIDUAL
        direction = "недооценка" if residual > 0 else "переоценка"
        out.append({"cohort": label, "n": n, "win_rate": winrate, "model": model,
                    "residual": residual, "significant": significant,
                    "note": (f"{direction} на {abs(residual) * 100:.0f} п.п."
                             if significant else "в пределах шума")})
    return out


def render(patterns: List[dict]) -> str:
    lines = ["🔍 ПАТТЕРНЫ REAL_BETS (факт − модель, когорты n≥30 — значимо)"]
    if not patterns:
        lines.append("Рассчитанных ставок с вероятностью модели пока нет.")
        return "\n".join(lines)
    for p in patterns:
        if not p["significant"]:
            lines.append(f"  {p['cohort']}: {p['note']}")
            continue
        lines.append(f"  Когорта {p['cohort']}: фактический winrate "
                     f"{p['win_rate'] * 100:.0f}%, модель {p['model'] * 100:.0f}% "
                     f"→ {p['note']} (n={p['n']})")
    return "\n".join(lines)
