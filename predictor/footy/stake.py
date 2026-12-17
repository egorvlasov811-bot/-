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

Platt/isotonic-коррекция p в EV/стейк автоматически НЕ включается, пока CLV
реальных ставок n<30 (calibration.py — отдельный слой с выключателем).
Reliability-гейт/бейдж (model_audit.rules) — только отбор/отображение,
не множитель p: защита от circular-калибровки.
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


def kelly_optimal(p: float, odds: float, lose: Optional[float] = None) -> float:
    """ЕДИНЫЙ источник формулы Kelly: (p·b − q)/b, b = кэф−1, q = 1−p
    (lose — доля проигрыша для рынков с возвратом). Все остальные модули
    (vbank, value, theory, express, карточки) вызывают её, не дублируют."""
    b = odds - 1
    if b <= 0:
        return 0.0
    q = (1 - p) if lose is None else lose
    return max(0.0, (p * b - q) / b)


def kelly_fraction(p: float, odds: float, fraction: float = KELLY_F,
                   cap: Optional[float] = None, lose: Optional[float] = None) -> float:
    """Дробный Kelly с потолком (единый источник для value/express/sgp)."""
    f = kelly_optimal(p, odds, lose=lose) * fraction
    return min(f, cap) if cap is not None else f


def recommend(p: float, odds: float, bank: Optional[float] = None,
              mode: str = "fixed", f: float = KELLY_F, db=None,
              now: Optional[datetime] = None, debias: bool = True) -> dict:
    """Рекомендованный стейк. fixed — тир как сейчас (без изменений);
    kelly — f·optimal с полом 0.5% и обрезкой по лимиту/экспозиции.
    В kelly-режиме p — СЫРАЯ вероятность: де-байас верхнего бакета
    (≥80% → −3 п.п.) применяется внутри один раз. debias=False — когда
    p де-байасирован выше по стеку (combo.period_legs / vbank.stake_for),
    чтобы не дублировать поправку."""
    from . import value_bets as vb
    # калибровка: vb.debias берёт сдвиги из model_audit.bucket_shifts
    # (все исходы снятых матчей, не circular); без значимых данных —
    # защитные −3 п.п. на ≥80%. Platt/isotonic в EV не вводятся.
    p_used = vb.debias(p) if (mode == "kelly" and debias) else p
    ev = p_used * odds - 1
    opt = kelly_optimal(p_used, odds)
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
            # Источник экспозиции — exposure.report: ЭФФЕКТИВНАЯ экспозиция
            # с корреляцией открытых ног (rho 0.5/0.2/0), НЕ простая сумма.
            # Ограничение: остаток лимита считается без новой ставки (она не
            # включена в eff) — после добавления ноги экспозицию пересчитает
            # следующий прогон.
            rep = exposure.report(db, now=now)
            head = max(0.0, rep["limit_pct"] - rep["eff_pct"])
            if pct > head:
                pct, capped = head, "экспозиция"
    elif mode == "kelly":
        pct = 0.0                       # перевеса нет — не ставим
    text = f"{pct * 100:.1f}% банка" + (f" ({base})" if base else "")
    if capped:
        text += f" ⚠️ обрезано: {capped}"
    return {"pct": pct, "optimal": opt, "p_used": p_used, "f": f, "mode": mode,
            "capped_by": capped, "rub": round(pct * bank, 2) if bank else None,
            "text": text}
