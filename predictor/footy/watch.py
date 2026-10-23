"""Сигнал «Пари отстала»: бесплатная перепроверка цен по разобранным матчам.

Утром (или когда ты открыл карточку) честный шанс исхода посчитан по линии
Pinnacle и лежит в vbank_cands. Таймер каждые 20 минут берёт свежую линию
Пари/Фонбета (один запрос на контору, без The Odds API) и пишет в Telegram,
если кэф исхода с шансом от MIN_PROB дорос до «брать от».

Важно: оценка шанса — на момент разбора. Контора часто поднимает кэф вслед
за движением рынка в ДРУГУЮ сторону — поэтому сигнал = «открой матч в боте»
(перепроверка обновит линию Pinnacle; если перевес остался — банк поставит сам).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Sequence

MIN_PROB = 0.55
HORIZON_H = 12.0
MIN_LEFT_MIN = 15
REALERT_STEP = 0.05          # повторный сигнал, если кэф вырос ещё на 0.05


def fresh_price(rubooks, row) -> Optional[tuple]:
    """(контора, кэф) по исходу кандидата из свежей линии."""
    ref = json.loads(row["ref"] or "{}")
    if ref.get("k") == "fb":
        from .data.rubk import price_for
        odds = rubooks.prices(row["home"], row["away"], row["kickoff"], row["competition"] or "")
        xs = [(b, price_for(o, ref["g"], ref["l"], ref.get("s"))) for b, o in odds.items()]
    elif ref.get("k") == "us":
        from .us_ru import _price
        odds = rubooks.us_prices(ref["sp"], row["home"], row["away"], row["kickoff"])
        xs = [(b, _price(o, tuple(ref["key"]))) for b, o in odds.items()]
    elif ref.get("k") == "combo":
        o = rubooks.marathon(row["home"], row["away"], row["competition"] or "") or {}
        xs = [("marathon", (o.get("combos") or {}).get(ref["code"]))]
    else:
        return None
    xs = [x for x in xs if x[1]]
    return max(xs, key=lambda x: x[1]) if xs else None


def scan(db, rubooks, now: Optional[datetime] = None) -> List[dict]:
    from .value import min_price
    from . import vbank
    now = now or datetime.now(timezone.utc)
    vbank._migrate(db)
    rows = db.execute(
        "SELECT rowid, * FROM vbank_cands WHERE ref IS NOT NULL AND prob >= ? AND kickoff > ? "
        "AND kickoff < ?", (MIN_PROB, (now + timedelta(minutes=MIN_LEFT_MIN)).isoformat(),
                            (now + timedelta(hours=HORIZON_H)).isoformat())).fetchall()
    hits = []
    for r in rows:
        try:
            fp = fresh_price(rubooks, r)
        except Exception:
            continue
        if not fp:
            continue
        book, x = fp
        db.execute("UPDATE vbank_cands SET price=?, book=?, ev=padj*?-1 WHERE rowid=? AND used=0",
                   (x, book, x, r["rowid"]))
        need = min_price(r["prob"])
        if x >= need and (r["alerted"] is None or x >= r["alerted"] + REALERT_STEP):
            db.execute("UPDATE vbank_cands SET alerted=? WHERE rowid=?", (x, r["rowid"]))
            hits.append({**dict(r), "now": x, "book": book, "need": need, "was": r["price"]})
    db.commit()
    return hits


def render(hits: Sequence[dict]) -> str:
    from . import style as st
    from .ru_names import ru
    names = {"pari": "Пари", "fonbet": "Фонбет", "marathon": "Марафон"}
    out = ["📈 <b>Кэф дорос до честного</b>"]
    for h in hits:
        out.append(f"• {st.esc(ru(h['home']))} — {st.esc(ru(h['away']))} "
                   f"({st.msk(h['kickoff'])} МСК): <b>{st.esc(h['bet'])}</b> — "
                   f"{names.get(h['book'], h['book'])} <b>{h['now']:.2f}</b>"
                   + (f" (было {h['was']:.2f})" if h.get("was") and h["was"] != h["now"] else "")
                   + f", брать от {h['need']:.2f}, шанс {h['prob'] * 100:.0f}%")
    out.append(f"<i>шанс посчитан при разборе (последний: {hits[-1]['ts'][11:16] if hits[-1].get('ts') else '?'} UTC). "
               "Открой матч в боте перед ставкой — он обновит линию Pinnacle: "
               "контора могла поднять кэф, потому что рынок ушёл в другую сторону.</i>")
    return "\n".join(out)


def run(db, rubooks, send: Callable[[int, str], None], chats: Sequence[int],
        now: Optional[datetime] = None) -> int:
    hits = scan(db, rubooks, now)
    if hits:
        text = render(hits)
        for c in chats:
            try:
                send(c, text)
            except Exception as e:
                print(f"send {c}: {e}")
    return len(hits)
