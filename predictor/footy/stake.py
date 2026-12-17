"""Размер ставки: Kelly с поправкой на overconfidence (только размер, не EV).

Классический Kelly: optimal = (p·b − q)/b, где b = кэф−1, q = 1−p.
Fractional Kelly: stake = f·optimal, f = 0.25 по умолчанию — защита от
overconfidence модели (аудит 16.12: на 80–90% перебор −3…−16 п.п.).
Сверху — дневной лимит (settings daily_limit, ₽) и остаток дневной
экспозиции (exposure.py), снизу — 0.5% банка (пол применяется только к
положительной рекомендации; нет перевеса → 0, не ставим).

Режимы: fixed (текущие тиры value_bets.stake_pct — поведение по умолчанию
не меняется) | kelly. Переключение: settings stake_mode или CLI --stake-mode.
Вероятности/EV не меняются — только размер ставки.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

KELLY_F = 0.25
MIN_PCT = 0.005
MODES = ("fixed", "kelly")


def mode(db=None) -> str:
    if db is None:
        return "fixed"
    try:
        r = db.execute("SELECT v FROM settings WHERE k='stake_mode'").fetchone()
        return r["v"] if r and r["v"] in MODES else "fixed"
    except Exception:
        return "fixed"


def kelly_optimal(p: float, odds: float) -> float:
    b = odds - 1
    if b <= 0:
        return 0.0
    return max(0.0, (p * b - (1 - p)) / b)


def recommend(p: float, odds: float, bank: Optional[float] = None,
              mode: str = "fixed", f: float = KELLY_F, db=None,
              now: Optional[datetime] = None) -> dict:
    """Рекомендованный стейк. fixed — тир как сейчас (без изменений);
    kelly — f·optimal с полом 0.5% и обрезкой по лимиту/экспозиции."""
    from . import value_bets as vb
    ev = p * odds - 1
    opt = kelly_optimal(p, odds)
    if mode == "kelly":
        raw = f * opt
        base = f"Kelly {opt * 100:.1f}% × {f:g}"
    else:
        raw = vb.stake_pct(ev)
        base = None
    pct, capped = raw, None
    if mode == "kelly" and raw > 0:
        pct = max(raw, MIN_PCT)
        if db is not None:
            from . import exposure, picks
            bank = bank or exposure._bank(db)
            r = picks.day_risk(db, now=now)
            if r["limit"] is not None and bank:
                left = max(0.0, r["limit"] - r["risk"]) / bank
                if pct > left:
                    pct, capped = left, "дневной лимит"
            rep = exposure.report(db, now=now)
            head = max(0.0, rep["limit_pct"] - rep["eff_pct"])
            if pct > head:
                pct, capped = head, "экспозиция"
    elif mode == "kelly":
        pct = 0.0                       # перевеса нет — не ставим
    text = f"{pct * 100:.1f}% банка" + (f" ({base})" if base else "")
    if capped:
        text += f" ⚠️ обрезано: {capped}"
    return {"pct": pct, "optimal": opt, "f": f, "mode": mode,
            "capped_by": capped, "rub": round(pct * bank, 2) if bank else None,
            "text": text}
