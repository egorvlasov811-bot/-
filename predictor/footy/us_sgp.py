"""SGP для НБА/НХЛ: совместная вероятность исходов ОДНОГО матча.

Как футбольный sgp.py, только счёт строится под вид спорта:
  * НХЛ — точное распределение итогового счёта: идём по ячейкам матрицы
    60 минут; ничейные ячейки ветвятся в ОТ (+1 гол победителю, доля хозяев —
    estimate_ot_home, буллиты считаем тем же +1). Рынки «reg*»/«team»
    проверяются по счёту основного времени, «ml»/«totals»/«spreads» — по
    итоговому (как у контор);
  * НБА — разница и тотал в модели независимы (Normal), совместная
    вероятность = произведение одиночных; корреляцию модель не несёт,
    наивная оценка совпадает с модельной — в цене комбо сказывается только
    маржа букмекера.

Ноги — в ключах HBet: ("ml","home"), ("totals","over","5.5"),
("spreads","away","1.5"), ("reg1x2","draw"), ("regdc","X2"),
("regtot","under","4.5"), ("regsp","home","-1"), ("team","away","over","2.5");
для НБА: ("ml",..), ("spreads",side,pt), ("totals",ou,line), ("team",side,ou,line).
"""

from __future__ import annotations

from typing import List, Optional

from . import value
from .sgp import SgpResult


def nhl_final_matrix(m60: List[List[float]], ot_home: float) -> List[List[float]]:
    """Матрица итогового счёта (с ОТ) из матрицы 60 минут."""
    size = len(m60)
    out = [[0.0] * (size + 1) for _ in range(size + 1)]
    for i, row in enumerate(m60):
        for j, p in enumerate(row):
            if i != j:
                out[i][j] += p
            else:
                out[i + 1][j] += p * ot_home
                out[i][j + 1] += p * (1 - ot_home)
    return out


def _key_pred(key: tuple):
    """Предикат над счётом i:j."""
    k = key[0]
    if k == "ml":
        return (lambda i, j: i > j) if key[1] == "home" else (lambda i, j: i < j)
    if k in ("totals", "regtot"):
        L = float(key[2])
        return (lambda i, j, L=L: i + j > L) if key[1] == "over" \
            else (lambda i, j, L=L: i + j < L)
    if k in ("spreads", "regsp"):
        pt = float(key[2])
        return (lambda i, j, pt=pt: i - j + pt > 0) if key[1] == "home" \
            else (lambda i, j, pt=pt: j - i + pt > 0)
    if k == "reg1x2":
        return {"home": lambda i, j: i > j, "draw": lambda i, j: i == j,
                "away": lambda i, j: i < j}[key[1]]
    if k == "regdc":
        return {"1X": lambda i, j: i >= j, "X2": lambda i, j: i <= j,
                "12": lambda i, j: i != j}[key[1]]
    if k == "team":
        L = float(key[3])
        base = (lambda i, j: i) if key[1] == "home" else (lambda i, j: j)
        return (lambda i, j, L=L, base=base: base(i, j) > L) if key[2] == "over" \
            else (lambda i, j, L=L, base=base: base(i, j) < L)
    raise ValueError(f"Непонятная нога SGP: {key!r}")


def nhl_sgp(m60: List[List[float]], ot_home: float, legs: List[tuple],
            book_odds: Optional[float] = None) -> SgpResult:
    """Совместная вероятность 2–4 ног одного матча НХЛ."""
    if not (2 <= len(legs) <= 4):
        raise ValueError("SGP: нужно 2–4 ноги одного матча")
    final_m = ("ml", "totals", "spreads")
    preds = [(_key_pred(k), k[0] in final_m) for k in legs]
    singles = [0.0] * len(legs)
    joint = 0.0
    for i, row in enumerate(m60):
        for j, p in enumerate(row):
            if not p:
                continue
            branches = [(i, j, p)] if i != j else \
                [(i + 1, j, p * ot_home), (i, j + 1, p * (1 - ot_home))]
            for fi, fj, fp in branches:
                ok = True
                for n, (f, is_final) in enumerate(preds):
                    hit = f(fi, fj) if is_final else f(i, j)
                    if hit:
                        singles[n] += fp
                    else:
                        ok = False
                if ok:
                    joint += fp
    res = SgpResult()
    res.joint_prob = joint
    res.legs = [(f"{k[0]} {k[1]}" + (f" {k[2]}" if len(k) > 2 else ""), s)
                for k, s in zip(legs, singles)]
    res.naive_prob = 1.0
    for _, s in res.legs:
        res.naive_prob *= s
    res.fair_odds = 1 / joint if joint > 0 else 0.0
    if book_odds is not None:
        res.book_odds = book_odds
        res.ev = joint * book_odds - 1.0
        res.kelly = value.kelly_fraction(joint, book_odds)
    return res


def nba_sgp(pred: dict, legs: List[tuple], model,
            book_odds: Optional[float] = None) -> SgpResult:
    """Совместная вероятность 2–4 ног НБА — модель разницы и тотала независимы."""
    if not (2 <= len(legs) <= 4):
        raise ValueError("SGP: нужно 2–4 ноги одного матча")
    singles = []
    for key in legs:
        k = key[0]
        if k == "ml":
            p = pred["p_home"] if key[1] == "home" else 1 - pred["p_home"]
        elif k == "spreads":
            p = model.p_cover(pred, float(key[2])) if key[1] == "home" \
                else model.p_cover(pred, -float(key[2]))
        elif k == "totals":
            p = model.p_over(pred, float(key[2])) if key[1] == "over" \
                else 1 - model.p_over(pred, float(key[2]))
        elif k == "team":
            p = model.p_team_over(pred, float(key[3]), key[1]) if key[2] == "over" \
                else 1 - model.p_team_over(pred, float(key[3]), key[1])
        elif k.startswith("totals_q"):
            # четверть ≈ ¼ игры: линия квартала ×4 против полного тотала
            # (аппроксимация; квартальных проекций в модели нет)
            p = model.p_over(pred, float(key[2]) * 4) if key[1] == "over" \
                else 1 - model.p_over(pred, float(key[2]) * 4)
        elif k.startswith("spreads_q"):
            p = model.p_cover(pred, float(key[2]) * 4) if key[1] == "home" \
                else model.p_cover(pred, -float(key[2]) * 4)
        else:
            raise ValueError(f"Непонятная нога SGP НБА: {key!r}")
        singles.append(p)
    res = SgpResult()
    res.joint_prob = 1.0
    for s in singles:
        res.joint_prob *= s
    res.legs = [(f"{k[0]} {k[1]}" + (f" {k[2]}" if len(k) > 2 else ""), s)
                for k, s in zip(legs, singles)]
    res.naive_prob = res.joint_prob
    res.fair_odds = 1 / res.joint_prob if res.joint_prob > 0 else 0.0
    if book_odds is not None:
        res.book_odds = book_odds
        res.ev = res.joint_prob * book_odds - 1.0
        res.kelly = value.kelly_fraction(res.joint_prob, book_odds)
    return res


def render_us(home: str, away: str, res: SgpResult,
              bankroll: Optional[float] = None) -> str:
    from .sgp import render_sgp
    return render_sgp(home, away, res, bankroll)
