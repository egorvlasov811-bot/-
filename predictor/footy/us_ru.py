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
    if key[0] == "ptot":              # тотал периода: ('ptot', '1', 'over', '0.5')
        return (((odds.get("periods") or {}).get(key[1]) or {})
                .get(f"{float(key[3]):g}") or {}).get(key[2])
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
        src = (reg.get("team1" if key[1] == "home" else "team2")
               or odds.get("team1" if key[1] == "home" else "team2") or {})
        return (src.get(f"{float(key[3]):g}") or {}).get(key[2])
    if key[0] == "pteam":    # инд. тотал периода: ('pteam', p, home/away, ou, line)
        src = ((odds.get("pteam") or {}).get(key[1]) or {}) \
            .get("team1" if key[2] == "home" else "team2") or {}
        return (src.get(f"{float(key[4]):g}") or {}).get(key[3])
    if key[0] == "psp":      # фора периода: ('psp', p, home/away, line)
        src = ((odds.get("pspreads") or {}).get(key[1]) or {}).get(key[2]) or {}
        return src.get(f"{float(key[3]):g}")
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
    v.ru_sport = sport      # для поправки на маржу Пари (repick)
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


PLAYABLE_EV = -0.02      # 🟡 «можно»: Пари ниже честного не больше чем на 2% (её маржа)
PLAYABLE_PROB = 0.55


def pari_shading(db=None) -> Dict[tuple, float]:
    """Оцененная маржа Пари по сегментам: median(fair − 1/кэф) по архиву
    кандидатов {(sport, grp): gap}. Ключей с <20 наблюдениями нет —
    тогда repick использует дефолт PLAYABLE_EV."""
    try:
        from . import vbank
        db = db or vbank.connect()
        rows = db.execute("SELECT sport, grp, prob, price FROM vbank_cands "
                          "WHERE price IS NOT NULL AND prob IS NOT NULL AND price > 1"
                          ).fetchall()
    except Exception:
        return {}
    import statistics
    by: Dict[tuple, list] = {}
    for r in rows:
        by.setdefault((r["sport"] or "football", r["grp"]), []).append(
            r["prob"] - 1 / r["price"])
    return {k: statistics.median(v) for k, v in by.items() if len(v) >= 20}


# «надёжные» тоталы НХЛ (ТБ 3.5 / ТБ 4 за 1.13–1.16): в лаборатории шанс 75%+
# заходил 74% при ожидании 82% (−13%) — берём только по честной цене и выше
CHEAP_TOTAL_PROB = 0.75


def cheap_total(b, ev: float) -> bool:
    return bool(b.key) and b.key[0] in ("totals", "regtot") and b.prob >= CHEAP_TOTAL_PROB \
        and ev < 0


def repick(v, conf_of, min_ev: float = 0.01, min_prob: float = 0.35,
           slack: float = 0.03) -> bool:
    """Совет по кэфу Пари/Фонбета — там, где ставит пользователь. Зарубежные
    цены (coolbet и т.п.) остаются справкой в v.foreign_picks.
      ✅ кэф конторы даёт ≥ min_ev к честному шансу (Pinnacle / подогнанная модель);
      🟡 шанс ≥ 55%, кэф ниже честного не больше чем на 2% — играбельно, если
         всё равно ставишь (маржа Пари), только одинаром.
    Модель не должна быть против (≥ шанс − slack). False — линии Пари нет."""
    if not any(getattr(b, "ru", None) for b in v.bets):
        return False
    v.foreign_picks = list(v.picks)
    good, ok = [], []
    from .cards import _blocked_segments
    from .picks import group_of
    from .review import _bucket
    off = _blocked_segments()        # сегменты, снятые ежедневным разбором
    shading = pari_shading()         # типичная маржа Пари по сегментам (поправка на линию)
    sport = getattr(v, "ru_sport", "football")
    for b in v.bets:
        if not b.ru or not sharp(v, b):
            continue
        if off and f"{group_of(b.label)}|{_bucket(b.prob)}" in off:
            continue
        if b.model is not None and b.model < b.prob - slack:
            continue
        ev = b.prob * b.ru - 1
        if cheap_total(b, ev):
            continue
        b.pick_price, b.pick_book = b.ru, b.ru_book
        grp = group_of(b.label)
        margin = shading.get((sport, grp))
        play_ev = -min(max(-margin, 0.02), 0.07) if margin is not None else PLAYABLE_EV
        if ev >= min_ev and b.prob >= min_prob:
            b.conf_label = conf_of(b, ev)   # все советы пишутся в picks (19.12)
            good.append((b, b.conf_label))
        elif ev >= play_ev and PLAYABLE_PROB <= b.prob <= 0.9:
            b.play_ok = True      # shadow-аналитика: «можно» сохраняется все, не только топ-2
            b.conf_label = "можно (маржа Пари)"
            ok.append((b, b.conf_label))
        else:
            b.lean_ok = True      # «не брать» (EV ниже маржи Пари) — тоже в shadow-аналитику
            b.conf_label = "не брать (маржа Пари)"
    good.sort(key=lambda x: -(x[0].prob * x[0].ru))
    ok.sort(key=lambda x: -(x[0].prob * x[0].ru))
    v.picks = good[:2] + ([] if good else ok[:2])
    priced = [b for b in v.bets if b.ru and sharp(v, b) and 0.5 <= b.prob <= 0.9]
    if priced:
        v.likely = max(priced, key=lambda b: b.prob)
        v.likely.pick_price, v.likely.pick_book = v.likely.ru, v.likely.ru_book
    return True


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
