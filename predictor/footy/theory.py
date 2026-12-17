"""Теории поверх ставок: размер ставки, малые выборки, серии, CLV, перекос конторы.

* kelly_stake — Келли: сколько ставить, чтобы банк рос и не обнулился. Берём
  четверть Келли и не больше безопасной доли из разбора; 🟡 (ниже честной на
  маржу) — Келли = 0, поэтому фикс 1% банка. Суммы — «живые» (не ровные), чтобы
  не выглядеть ботом для конторы (она режет лимиты выигрывающим).
* shrink — байесовское сжатие: на малой выборке результат сегмента тянем к
  ожиданию, пока ставок мало (n против PRIOR_N «виртуальных» ставок).
* streaks — какая серия проигрышей нормальна для наших шансов и насколько
  необычна текущая (защита от «тильта»).
* clv — брали ли мы кэф лучше, чем Пари дал перед стартом (close_price пишет
  проверка перед матчем). Устойчиво > 0 — признак, что цену берём правильно.
* shading — где Пари режет сильнее: фаворит или аутсайдер, «больше» или «меньше».
* signals — заработал ли сигнал «Пари отстала».
"""

from __future__ import annotations

import random
import re
from typing import Dict, List, Optional, Sequence, Tuple

KELLY_PART = 0.25
PLAY_FRACTION = 0.01
PRIOR_N = 30
MARGIN_PRIOR = -0.04          # ожидание ROI без перевеса: маржа Пари


# ------------------------------------------------------------------ Келли
def kelly(p: float, price: float) -> float:
    """Доля банка по Келли (0 — ставка без перевеса). Единый источник — stake.py."""
    if not p or not price or price <= 1:
        return 0.0
    from . import stake
    return stake.kelly_optimal(p, price)


def _human(x: float) -> float:
    """Сумма, похожая на ставку человека: до 10₽, без «кратно 100» на больших."""
    v = max(10.0, round(x / 10) * 10)
    if v >= 200 and v % 100 == 0:
        v -= 10
    return v


def kelly_stake(p: float, price: float, bank: Optional[float],
                cap: float = 0.03) -> Optional[Tuple[float, str]]:
    """(сумма, пояснение) для ставки по цене price при шансе p; None — без банка."""
    if not bank or not price:
        return None
    k = kelly(p, price)
    if k > 0:
        from . import stake
        f = min(cap, k * stake.KELLY_F)
        return _human(bank * f), f"¼ Келли — {f * 100:.1f}% банка"
    if p * price >= 0.98 - 1e-9:
        return _human(bank * PLAY_FRACTION), "перевеса нет — фикс 1% банка"
    return None


# ------------------------------------------------------------------ малые выборки
def shrink(act: float, exp: float, n: int, prior_n: int = PRIOR_N) -> float:
    """Заход сегмента, сжатый к обещанному: на 10 ставках почти обещанный, на 300 — свой."""
    return (act * n + exp * prior_n) / (n + prior_n)


def shrink_roi(roi: float, n: int, prior_n: int = PRIOR_N, prior: float = MARGIN_PRIOR) -> float:
    return (roi * n + prior * prior_n) / (n + prior_n)


# ------------------------------------------------------------------ серии
def streaks(probs: Sequence[float], current: int, sims: int = 3000,
            seed: int = 11) -> Dict[str, float]:
    """Самая длинная серия проигрышей на этих шансах: типичная (медиана), редкая (95%)
    и доля симуляций, где встречается серия не короче текущей."""
    if not probs:
        return {}
    rnd = random.Random(seed)
    longest = []
    hit = 0
    for _ in range(sims):
        run = best = 0
        for p in probs:
            if rnd.random() < p:
                run = 0
            else:
                run += 1
                best = max(best, run)
        longest.append(best)
        hit += best >= current if current else 0
    longest.sort()
    return {"median": longest[len(longest) // 2], "p95": longest[int(len(longest) * 0.95)],
            "p_current": hit / sims if current else 1.0, "n": len(probs)}


def current_streak(results: Sequence[float]) -> int:
    """Проигрышей подряд с конца (возвраты пропускаем)."""
    n = 0
    for r in reversed(results):
        if r == 0.5:
            continue
        if r == 0:
            n += 1
        else:
            break
    return n


# ------------------------------------------------------------------ CLV
def clv(rows) -> Optional[Dict[str, float]]:
    """По ставкам с ценой совета и ценой Пари перед стартом (close_price)."""
    xs = [r["price"] / r["close_price"] - 1 for r in rows
          if r["price"] and r["close_price"] and r["close_price"] > 1]
    if not xs:
        return None
    return {"n": len(xs), "mean": sum(xs) / len(xs), "beat": sum(1 for x in xs if x > 0) / len(xs),
            "worse": sum(1 for x in xs if x < 0) / len(xs)}


# ------------------------------------------------------------------ перекос конторы
def side_class(bet: str, prob: float) -> str:
    """Класс ставки для перекоса: фаворит/аутсайдер (исходы, форы), больше/меньше."""
    t = bet.lower()
    if re.search(r"ж/к|углов", t):          # раньше тоталов: «Ж/К ТБ 3.5» — не голы
        return "карточки/угловые"
    if re.search(r"(?<!\w)обе(?!\w)", t):    # не «Победа»
        return "обе забьют"
    if re.search(r"\bтб\b|больше|итб", t):
        return "больше"
    if re.search(r"\bтм\b|меньше|итм", t):
        return "меньше"
    return "фаворит" if prob >= 0.5 else "аутсайдер"


def shading(rows) -> List[Tuple[str, int, float, float, float]]:
    """[(класс, n, средняя маржа Пари, заход, ждали)] — где Пари режет сильнее."""
    by: Dict[str, list] = {}
    for r in rows:
        if r["price"] and r["prob"]:
            by.setdefault(side_class(r["bet"], r["prob"]), []).append(r)
    out = []
    for k, rs in by.items():
        dec = [r for r in rs if r["result"] in (0, 1)]
        if len(rs) < 10:
            continue
        margin = sum(1 - r["prob"] * r["price"] for r in rs) / len(rs)
        act = sum(1 for r in dec if r["result"] == 1) / len(dec) if dec else float("nan")
        exp = sum(r["prob"] for r in dec) / len(dec) if dec else float("nan")
        out.append((k, len(rs), margin, act, exp))
    return sorted(out, key=lambda x: x[2])


# ------------------------------------------------------------------ сигнал «Пари отстала»
def signals(db) -> Optional[Dict[str, float]]:
    rs = [r for r in db.execute("SELECT * FROM picks WHERE source='signal' AND result IN (0,0.5,1)")]
    if not rs:
        return None
    ret = sum(r["price"] if r["result"] == 1 else 1.0 if r["result"] == 0.5 else 0 for r in rs)
    dec = [r for r in rs if r["result"] != 0.5] or rs
    return {"n": len(rs), "roi": ret / len(rs) - 1,
            "act": sum(1 for r in dec if r["result"] == 1) / len(dec),
            "exp": sum(r["prob"] or 0 for r in dec) / len(dec)}


# ------------------------------------------------------------------ связанные ставки
def correlated(legs: Sequence[Tuple[str, str]]) -> List[str]:
    """Предупреждения по купону [(хозяева, гости)]: один матч дважды, одна команда в разных матчах."""
    from .coupon import team_score
    out = []
    for i in range(len(legs)):
        for j in range(i + 1, len(legs)):
            (h1, a1), (h2, a2) = legs[i], legs[j]
            same = team_score(h1, h2) >= 0.8 and team_score(a1, a2) >= 0.8
            if same:
                out.append(f"«{h1} — {a1}» в купоне дважды: ставки связаны, это почти одна "
                           "ставка с двойным риском — посчитай их одной строкой через «и»")
                continue
            for x in (h1, a1):
                for y in (h2, a2):
                    if team_score(x, y) >= 0.85:
                        out.append(f"«{x}» в двух событиях — исходы связаны (форма, состав), "
                                   "риск выше, чем кажется")
    return out
