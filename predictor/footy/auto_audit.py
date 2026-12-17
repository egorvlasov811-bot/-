"""Авто-аудит модели по CLV реальных ставок + рекомендации (НЕ авто-ставки).

Берёт последние 50–100 рассчитанных ставок real_bets, считает CLV по
когортам (спорт × рынок × диапазон кэфа):
  * CLV < 0 при n ≥ 30 → «снизить уверенность на X п.п.» (X = |CLV|, потолок 5);
  * CLV > 0 при n ≥ 30 → «можно повысить объём» (рекомендация, не автоставка);
  * n < 30 → «недостаточно данных».
Значимые паттерны pattern_finder включаются в рекомендации.
CLI: python -m footy auto-audit [--days 30] [--json] [--send].
"""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import List, Optional

COHORT_MIN_N = 30
MAX_PP = 5


def audit(db, days: int = 30, limit: int = 100,
          now: Optional[datetime] = None) -> dict:
    from . import pattern_finder
    from .real_bets import odds_bucket
    now = now or datetime.now(timezone.utc)
    q = ("SELECT * FROM real_bets WHERE actual_result IN ('won','lost') "
         "AND clv IS NOT NULL")
    params: list = []
    if days and days > 0:
        q += " AND date >= ?"
        params.append((now - timedelta(days=days)).date().isoformat())
    q += " ORDER BY date DESC, id DESC LIMIT ?"
    params.append(limit)
    try:
        rows = db.execute(q, params).fetchall()
    except sqlite3.OperationalError:
        rows = []
    buckets: dict = {}
    for r in rows:
        buckets.setdefault((r["sport"], r["market"], odds_bucket(r["odds"])),
                           []).append(r)
    cohorts, recs = [], []
    for (sport, market, bucket), rs in sorted(buckets.items()):
        n = len(rs)
        clv = sum(r["clv"] for r in rs) / n
        label = f"{sport} {market} {bucket}"
        c = {"cohort": label, "n": n, "clv": clv}
        cohorts.append(c)
        if n < COHORT_MIN_N:
            c["recommendation"] = f"недостаточно данных (n={n} < {COHORT_MIN_N})"
        elif clv < 0:
            pp = min(MAX_PP, max(1, math.ceil(abs(clv) * 100)))
            c["recommendation"] = f"снизить уверенность на {pp} п.п."
            c["pp"] = pp
            recs.append(f"{label}: CLV {clv * 100:+.1f}% → снизить уверенность "
                        f"на {pp} п.п. (модель overconfident)")
        else:
            c["recommendation"] = "можно повысить объём (рекомендация, не автоставка)"
            recs.append(f"{label}: CLV {clv * 100:+.1f}% → можно повысить объём")
    patterns = [p for p in pattern_finder.find(db, days=days, limit=limit, now=now)
                if p["significant"]]
    for p in patterns:
        recs.append(f"паттерн {p['cohort']}: winrate {p['win_rate'] * 100:.0f}% против "
                    f"модели {p['model'] * 100:.0f}% → {p['note']} (n={p['n']})")
    worst = min((c for c in cohorts if c["n"] >= COHORT_MIN_N and c["clv"] < 0),
                key=lambda c: c["clv"], default=None)
    summary = (f"Модель overconfident на {worst['cohort']} (CLV {worst['clv'] * 100:+.1f}%), "
               f"рекомендуем снизить вероятности на {worst['pp']} п.п."
               if worst else "Значимых отрицательных CLV-когорт (n≥30) нет.")
    return {"days": days, "settled": len(rows), "cohorts": cohorts,
            "patterns": patterns, "recommendations": recs, "summary": summary}


def render(rep: dict) -> str:
    lines = [f"🧪 АВТО-АУДИТ МОДЕЛИ (real_bets, последние {rep['days']} дн., "
             f"рассчитано {rep['settled']})", rep["summary"]]
    if rep["cohorts"]:
        lines.append("CLV по когортам (спорт × рынок × кэф):")
        for c in rep["cohorts"]:
            lines.append(f"  {c['cohort']}: CLV {c['clv'] * 100:+.2f}% · n={c['n']} "
                         f"→ {c['recommendation']}")
    if rep["recommendations"]:
        lines.append("Рекомендации:")
        for r in rep["recommendations"]:
            lines.append(f"  • {r}")
    lines.append("Это рекомендации и поправка вероятностей (calibration), "
                 "авто-ставок нет — ставишь вручную.")
    return "\n".join(lines)
