"""Комбо одного матча вместо экспресса: «Бавария не проиграет и ТБ 2.5».

Шанс считается по той же матрице счёта, что и /купон (coupon.fitted_matrix:
λ, подогнанные под честную линию 1X2, ТБ 2.5 и ОЗ), — то есть с учётом
связи событий: фаворит выигрывает чаще в матчах с голами, поэтому
«победа и ТБ 1.5» вероятнее, чем произведение шансов.

Комбо — не перевес сам по себе: контора закладывает в «результат + тотал»
обычно больше маржи, чем в одинар. Плюс в том, что это одно событие вместо
трёх независимых ног экспресса. Брать — только если кэф не ниже «брать от».
В архив пишется как COMBO, условия кодами (П1/1X/ТБ/обе забьют), чтобы их
мог рассчитать picks.settle_football.
"""

from __future__ import annotations

from typing import List

from .ru_names import ru
from .value import min_price

LO, HI = 0.55, 0.80          # от 55% (на архиве шансам от 55% можно верить) до «железа»
SPREAD = 0.04                # ± к шансу: модель связи событий — ещё одно допущение
TOP = 3

# (код для архива, подпись; {s} — команда)
SIDE = (("{c} и ТБ 1.5", "{s} победит и ТБ 1.5"),
        ("{c} и ТБ 2.5", "{s} победит и ТБ 2.5"),
        ("{c} и обе забьют", "{s} победит и обе забьют"),
        ("{dc} и ТБ 1.5", "{s} не проиграет и ТБ 1.5"),
        ("{dc} и ТБ 2.5", "{s} не проиграет и ТБ 2.5"),
        ("{dc} и обе забьют", "{s} не проиграет и обе забьют"))
NEUTRAL = (("обе забьют и ТБ 2.5", "Обе забьют и ТБ 2.5"),
           ("12 и ТБ 2.5", "Без ничьей и ТБ 2.5"))


def candidates(d: dict) -> List[dict]:
    """Все стандартные комбо матча с шансом (без фильтра)."""
    from .coupon import CouponError, parse_bet, price_bet
    out = []
    items = list(NEUTRAL)
    for side, c, dc in (("home", "П1", "1X"), ("away", "П2", "X2")):
        items += [(code.format(c=c, dc=dc), label.format(s=ru(d[side]))) for code, label in SIDE]
    # остальные комбо, которые есть в линии конторы (ТМ, ничья, другие линии)
    known = {c for c, _ in items}
    words = {"П1": f"{ru(d['home'])} победит", "П2": f"{ru(d['away'])} победит",
             "1X": f"{ru(d['home'])} не проиграет", "X2": f"{ru(d['away'])} не проиграет",
             "12": "Без ничьей", "X": "Ничья", "обе забьют": "Обе забьют"}
    for odds in (d.get("ru_odds") or {}).values():
        for code in odds.get("combos") or {}:
            if code not in known:
                known.add(code)
                head, tail = code.split(" и ", 1)
                items.append((code, f"{words.get(head, head)} и {tail}"))
    for code, label in items:
        try:
            legs = parse_bet(code, d)
            pr = price_bet(d, legs, None)
        except (CouponError, KeyError, ValueError):
            continue
        p = pr.win
        book, price = ru_price(d, code)
        out.append({"bet": code, "label": label, "prob": p, "singles": pr.singles,
                    "lo": max(0.0, p - SPREAD), "hi": min(1.0, p + SPREAD),
                    "need": min_price(p), "status": "COMBO", "price": price, "book": book})
    return out


def ru_price(d: dict, code: str):
    """Лучший кэф комбо у российских контор (пока — Марафон, у него рынки
    подписаны словами; коды комбо Пари без справочника не расшифровать)."""
    best = ("", None)
    for book, odds in (d.get("ru_odds") or {}).items():
        x = (odds.get("combos") or {}).get(code)
        if x and (best[1] is None or x > best[1]):
            best = (book, x)
    return best


def value(d: dict, min_prob: float = 0.5) -> List[dict]:
    """Комбо, где кэф конторы не ниже «брать от» (шанс от min_prob)."""
    if not d.get("lambda") or not d.get("1x2"):
        return []
    cs = [c for c in candidates(d) if c["price"] and c["prob"] >= min_prob
          and c["price"] >= c["need"]]
    return sorted(cs, key=lambda c: -(c["prob"] * c["price"]))


def suggest(d: dict, top: int = TOP) -> List[dict]:
    """Лучшие комбо: шанс 55–80%, сначала вероятнее; не больше одного на
    «основу» (П1 / 1X / …), чтобы не советовать почти одно и то же."""
    if not d.get("lambda") or not d.get("1x2"):
        return []
    cs = [c for c in candidates(d) if LO <= c["prob"] <= HI
          # комбо должно заметно поднимать кэф над самой сильной ногой, иначе бери одинар
          and min(c["singles"] or [1.0]) - c["prob"] >= 0.05]
    cs.sort(key=lambda c: -c["prob"])
    out, base = [], set()
    for c in value(d)[:1]:        # комбо с ценой выше честной — первым
        out.append(c)
        base.add(c["bet"].split(" и ")[0])
    for c in cs:
        b = c["bet"].split(" и ")[0]
        if b in base:
            continue
        base.add(b)
        out.append(c)
        if len(out) >= top:
            break
    return out


def lines(d: dict, combos: List[dict]) -> List[str]:
    from . import style as st
    if not combos:
        return []
    names = {"marathon": "Марафон", "pari": "Пари", "fonbet": "Фонбет"}
    out = ["🧩 <b>Комбо в одном матче</b> <i>(вместо экспресса)</i>"]
    for c in combos:
        ok = c.get("price") and c["price"] >= c["need"]
        where = (f" · {names.get(c['book'], c['book'])} {c['price']:.2f}"
                 f" ({(c['prob'] * c['price'] - 1) * 100:+.0f}%)") if c.get("price") else ""
        out.append(f"{'✅' if ok else '•'} <b>{st.esc(c['label'])}</b> — шанс "
                   f"{c['lo'] * 100:.0f}–{c['hi'] * 100:.0f}% · брать от {c['need']:.2f}{where}")
    out.append("<i>кэф комбо в Пари сверяй сам («Результат + тотал», «Обе забьют + исход»): "
               "ниже порога — не брать, у комбо маржа обычно выше</i>")
    return out
