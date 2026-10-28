"""Бумажные ставки footy: «ставка» без денег на каждый разобранный матч.

Советов с VALUE мало, и статистика по ним копится неделями. Здесь бот сам
«ставит» по КАЖДОМУ матчу, который разобрал (карточка, сборка дня, дайджест),
— без лишних кредитов, из уже посчитанного разбора:
    TOP   — самый вероятный разумный исход (шанс 55–88%);
    PRICE — исход от 55%, где контора режет меньше всего (с её кэфом);
    COMBO — лучшее комбо одного матча (combos.suggest).
Пишется в picks с source='paper' (одна ставка каждого вида на матч в день,
ПЕРВЫЙ разбор — без подглядывания в будущее) и рассчитывается тем же
picks.grade. Точность линии/модели/Elo по 1X2 считает journal (снимки).
Выключить: FOOTY_PAPER='' (тесты так и делают).
"""

from __future__ import annotations

import os
from typing import Optional

SCHEMA = """
CREATE UNIQUE INDEX IF NOT EXISTS picks_paper_uniq
  ON picks(source, home, away, status, substr(kickoff, 1, 10)) WHERE source = 'paper';
"""


def enabled() -> bool:
    return bool(os.environ.get("FOOTY_PAPER", "1"))


def connect(path: Optional[str] = None):
    from . import picks
    db = picks.connect(path)
    db.executescript(SCHEMA)
    return db


# ------------------------------------------------------------------ запись
def record_football(d: dict, db=None) -> int:
    """Бумажные ставки по разбору матча; возвращает число новых."""
    if not enabled() or not d.get("home") or not d.get("kickoff"):
        return 0
    try:   # лаборатория песочницы: тесты Ж/К, ТБ, ТМ, угловых по цене Пари
        from . import sandbox
        sandbox.lab_record(d)
    except Exception as e:
        print(f"lab: {e}")
    from . import picks
    from .cards import card_picks, bet_name
    from .value import min_price
    db = db or connect()
    db.executescript(SCHEMA)
    ko = d["kickoff"]
    cp = card_picks(d)
    items = []
    from .cards import _ru_best

    def item(status, r):
        b = _ru_best(r) if cp["has_ru"] else None
        return (status, bet_name(r["label"], r.get("side")), r["prob"],
                b[1] if b else r.get("best"), b[0] if b else (r.get("book") or ""))
    if cp.get("likely") is not None:
        items.append(item("TOP", cp["likely"]))
    rec = cp.get("recommended")
    if rec is not None and (cp.get("likely") is None or rec["label"] != cp["likely"]["label"]):
        items.append(item("PRICE", rec))     # совпало с TOP — не задваиваем
    if cp.get("combos_lab"):     # бумага меряет комбо и когда они выключены в советах
        c = cp["combos_lab"][0]
        items.append(("COMBO", c["bet"], c["prob"], None, ""))
    n = 0
    for status, bet, p, price, book in items:
        if picks.add_pick(db, source="paper", home=d["home"], away=d["away"], kickoff=ko,
                          competition=d.get("competition", ""), bet=bet, prob=p,
                          need=min_price(p), price=price, book=book, status=status):
            n += 1
    return n


def record_us(sport: str, v, db=None) -> int:
    """НХЛ/НБА: TOP — самый вероятный исход с кэфом (55–88%), PRICE — исход
    от 55% с лучшим ожиданием по лучшему кэфу."""
    if not enabled():
        return 0
    from . import picks
    from .value import min_price
    db = db or connect()
    g = v.game
    bets = [b for b in v.bets if b.best and 0.55 <= b.prob <= 0.88]
    items = []
    if bets:
        top = max(bets, key=lambda b: b.prob)
        items.append(("TOP", top, top.best))
        pr = max(bets, key=lambda b: b.prob * b.best)
        if pr.label != top.label:
            items.append(("PRICE", pr, pr.best))
    n = 0
    for status, b, price in items:
        if picks.add_pick(db, source="paper", sport=sport, home=g.home, away=g.away,
                          kickoff=g.start, bet=b.label, prob=b.prob, need=min_price(b.prob),
                          price=price, status=status):
            n += 1
    return n


# ------------------------------------------------------------------ отчёт
TITLES = {"TOP": "самый вероятный", "PRICE": "лучшая цена от 55%", "COMBO": "комбо"}


def render(db) -> str:
    from . import picks
    pp = picks.report(db).get("paper") or {}
    out = ["📓 Бумажные ставки footy (без денег, на каждый разобранный матч)"]
    if not (pp.get("all") or {}).get("n"):
        out.append("  пока нет рассчитанных")
    for s in ("TOP", "PRICE", "COMBO"):
        x = (pp.get("by_status") or {}).get(s) or {}
        if x.get("n"):
            out.append("  " + picks._line(TITLES[s], x))
    for k, s in (pp.get("by_prob") or {}).items():
        if s.get("n"):
            out.append("  " + picks._line(f"шанс {k}", s))
    out.append(f"  ждут итога: {pp.get('pending', 0)}")
    return "\n".join(out)
