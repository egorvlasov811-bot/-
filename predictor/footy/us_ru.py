"""Кэфы Пари/Фонбета для НХЛ/НБА в разборе матча (бесплатно, без кредитов).

Честная вероятность — по линии Pinnacle (The Odds API), цена — российской
конторы: ставка в плюсе, только если её кэф не ниже «брать от».
"""

from __future__ import annotations

from typing import List, Optional

RU_NAMES = {"pari": "Пари", "fonbet": "Фонбет"}


def _price(odds: dict, key: tuple) -> Optional[float]:
    if not key:
        return None
    if key[0] == "ml":
        return (odds.get("ml") or {}).get(key[1])
    if key[0] == "totals":
        return ((odds.get("totals") or {}).get(f"{float(key[2]):g}") or {}).get(key[1])
    if key[0] == "spreads":
        return ((odds.get("spreads") or {}).get(key[1]) or {}).get(f"{float(key[2]):g}")
    reg = odds.get("reg") or {}       # НХЛ, основное время (Пари/Фонбет)
    if key[0] == "reg1x2":
        return (reg.get("1x2") or {}).get(key[1])
    if key[0] == "regdc":
        return (reg.get("dc") or {}).get(key[1])
    if key[0] == "regtot":
        return ((reg.get("totals") or {}).get(f"{float(key[2]):g}") or {}).get(key[1])
    if key[0] == "regsp":
        return ((reg.get("spreads") or {}).get(key[1]) or {}).get(f"{float(key[2]):g}")
    if key[0] == "team":
        src = reg.get("team1" if key[1] == "home" else "team2") or {}
        return (src.get(f"{float(key[3]):g}") or {}).get(key[2])
    return None


REG_KEYS = ("reg1x2", "regdc", "regtot", "regsp", "team")


def sharp(v, b) -> bool:
    """Честная цена исхода — от Pinnacle? Линии, которых у Pinnacle нет, движок
    берёт средним по конторам (иногда это одна контора) — на них не ставим."""
    if b.key and b.key[0] in REG_KEYS:
        # основное время: модель, подогнанная под победу и тотал Pinnacle
        return bool(getattr(v, "fitted", False))
    pin = (getattr(v, "per_book", None) or {}).get("pinnacle") or {}
    return _price(pin, b.key) is not None


def attach(v, sport: str, rubooks=None) -> int:
    """Проставляет b.ru / b.ru_book; возвращает число исходов с кэфом конторы."""
    import os
    if rubooks is None:
        if not os.environ.get("FOOTY_RU_BOOKS", "pari,fonbet"):
            return 0
        from .data.rubk import RuBooks
        rubooks = RuBooks(books=["pari", "fonbet"])
    g = v.game
    prices = rubooks.us_prices(sport, g.home, g.away, g.start)
    v.ru_odds = prices      # для поправки на движение линии (watch)
    n = 0
    for b in v.bets:
        best = None
        for book, odds in prices.items():
            x = _price(odds, b.key)
            if x and (best is None or x > best[1]):
                best = (book, x)
        if best:
            b.ru_book, b.ru = best
            n += 1
    return n


def lines(v) -> List[str]:
    from . import style as st
    from .value import min_price
    bets = [b for b in v.bets if b.ru and 0.45 <= b.prob <= 0.9 and sharp(v, b)]
    if not bets:
        return []
    bets.sort(key=lambda b: -(b.prob * b.ru))
    out = ["🇷🇺 <b>Пари/Фонбет против честной цены</b>"]
    for b in bets[:3]:
        need = min_price(b.prob)
        ok = b.ru >= need
        out.append(f"{'✅' if ok else '•'} {st.esc(b.label)} — {RU_NAMES.get(b.ru_book, b.ru_book)} "
                   f"{b.ru:.2f}, брать от {need:.2f} ({(b.prob * b.ru - 1) * 100:+.0f}%)")
    return out
