"""Прогнозы каперов, которые пользователь пересылает боту ВРУЧНУЮ.

nb-bet и похожие сайты запрещают программное копирование — бот их не качает.
Зато можно прислать: «/tip 11124» и строки «Команда - Команда: ставка кэф»
(можно дату «24.10» первой строкой). Записывается в архив picks с
source='tipster', note='<профиль>', рассчитывается по счёту тем же
picks.grade; карточка матча показывает прогноз капера, /mybets — как
заходят прогнозы каждого капера.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import List, Optional, Tuple

HELP = ("Прогноз капера (вручную):\n/tip 11124\nКрузейро - Ремо: П1 1.75\n"
        "Палмейрас - Сантос: ТБ 2.5 1.90\n\n"
        "Первое слово — профиль/имя капера; дата «24.10» отдельной строкой — если не сегодня.")


def parse(text: str, today: Optional[date] = None) -> Tuple[str, List[tuple], List[str]]:
    """-> (профиль, [(home, away, ставка, кэф, день)], ошибки)."""
    from .coupon import CouponError, split_match, split_price
    today = today or datetime.now(timezone.utc).date()
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if not lines:
        return "", [], ["пусто"]
    head = lines[0].split(None, 1)
    profile = head[0].strip()
    rest = ([head[1]] if len(head) > 1 else []) + lines[1:]
    day, out, errs = today, [], []
    for l in rest:
        m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?", l)
        if m:
            y = int(m.group(3)) if m.group(3) else today.year
            day = date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
            continue
        try:
            h, a, bet = split_match(l)
        except CouponError as e:
            errs.append(f"«{l}»: {e}")
            continue
        bet, price = split_price(bet)
        out.append((h, a, bet, price, day.isoformat()))
    return profile, out, errs


def record(db, text: str, today: Optional[date] = None) -> Tuple[str, int, List[str]]:
    from . import picks
    profile, rows, errs = parse(text, today)
    n = 0
    for h, a, bet, price, day in rows:
        if picks.add_pick(db, source="tipster", home=h, away=a, kickoff=day, bet=bet,
                          price=price, note=profile):
            n += 1
    return profile, n, errs


def for_match(db, home: str, away: str, kickoff: str) -> List[dict]:
    """Прогнозы каперов на этот матч (±1 день, названия по-русски или нет)."""
    from .coupon import team_score
    from .ru_names import ru
    day = (kickoff or "")[:10]
    if not day:
        return []
    rows = db.execute("SELECT * FROM picks WHERE source='tipster' AND abs(julianday(substr(kickoff,1,10))"
                      " - julianday(?)) <= 1", (day,)).fetchall()
    out = []
    for r in rows:
        sh = max(team_score(r["home"], home), team_score(r["home"], ru(home)))
        sa = max(team_score(r["away"], away), team_score(r["away"], ru(away)))
        if min(sh, sa) >= 0.6 and max(sh, sa) >= 0.8:
            out.append({"profile": r["note"], "bet": r["bet"], "price": r["price"]})
    return out


def report(db) -> str:
    from . import picks
    profs = [r[0] for r in db.execute("SELECT DISTINCT note FROM picks WHERE source='tipster'")]
    if not profs:
        return "📝 Каперы (вручную): пока никого — пришли прогноз командой /tip"
    out = ["📝 Каперы (вручную):"]
    for p in profs:
        rows = db.execute("SELECT * FROM picks WHERE source='tipster' AND note=?", (p,)).fetchall()
        s = picks._stats(rows)
        pend = sum(1 for r in rows if r["result"] is None)
        out.append("  " + picks._line(p, s) + (f" · ждут итога {pend}" if pend else ""))
    return "\n".join(out)
