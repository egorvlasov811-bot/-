"""Итог открытого матча: что бот советовал и что зашло — отдельным сообщением.

Кнопки бота редактируют одно сообщение, поэтому разбор матча в чате не
остаётся. Когда матч открыт (футбольная карточка или разбор NHL), запоминаем:
кто смотрел (chat), «самый вероятный» и «ближе всего к цене» — в архив как
source='card' (их рассчитает обычный picks.grade). После игры, когда всё
рассчитано, watch (каждые 20 минут) присылает «📋 Итог матча»: каждый совет
с % и кэфом и ✅/❌, плюс твои ставки на этот матч.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Sequence, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS card_views (
  chat INTEGER, sport TEXT, home TEXT, away TEXT, kickoff TEXT,
  created_at TEXT, sent_at TEXT,
  PRIMARY KEY (chat, sport, home, away, kickoff)
);
"""
WAIT_MIN_H = 2.5        # раньше матч точно не рассчитан
GIVE_UP_H = 30          # дольше не ждём расчёта: шлём, что есть
MAX_AGE_D = 4

MARK = {1.0: "✅", 0.5: "↩️", 0.0: "❌", None: "⏳"}
TITLES = {"TOP": "Самый вероятный", "PRICE": "Ближе всего к цене"}

Item = Tuple[str, str, float, Optional[float], str]     # (status, bet, prob, price, book)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ko(s: str) -> Optional[datetime]:
    try:
        t = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ что показали
def football_items(d: dict) -> List[Item]:
    from .cards import _ru_best, bet_name, card_picks
    cp = card_picks(d)

    def item(status, r):
        b = _ru_best(r) if cp["has_ru"] else None
        return (status, bet_name(r["label"], r.get("side")), r["prob"],
                b[1] if b else r.get("best"), b[0] if b else (r.get("book") or ""))
    out = []
    if cp.get("likely") is not None:
        out.append(item("TOP", cp["likely"]))
    rec = cp.get("recommended")
    if rec is not None and (cp.get("likely") is None or rec["label"] != cp["likely"]["label"]):
        out.append(item("PRICE", rec))
    return out


def hockey_items(v) -> List[Item]:
    out = []
    lk = getattr(v, "likely", None)
    if lk is not None:
        out.append(("TOP", lk.label, lk.prob, getattr(lk, "ru", None) or lk.best,
                    getattr(lk, "ru_book", "") or ""))
    priced = [b for b in getattr(v, "bets", []) if getattr(b, "ru", None) and 0.55 <= b.prob <= 0.93]
    if priced:
        best = max(priced, key=lambda b: (round(b.prob * b.ru, 3), b.prob))
        if lk is None or best.label != lk.label:
            out.append(("PRICE", best.label, best.prob, best.ru, best.ru_book or "pari"))
    return out


def remember(db, chat: int, sport: str, home: str, away: str, kickoff: str,
             items: Sequence[Item]) -> None:
    """Матч открыт в чате: запомнить зрителя и записать «самый вероятный» и «по цене»."""
    from . import picks
    from .value import min_price
    if not (home and away and kickoff):
        return
    db.executescript(SCHEMA)
    for status, bet, p, price, book in items:
        if db.execute("SELECT 1 FROM picks WHERE source='card' AND home=? AND away=? AND bet=? "
                      "AND substr(kickoff,1,10)=?", (home, away, bet, kickoff[:10])).fetchone():
            continue      # первый показ остаётся — как у советов footy
        picks.add_pick(db, source="card", sport=sport, home=home, away=away, kickoff=kickoff,
                       bet=bet, prob=p, need=min_price(p) if p else None, price=price,
                       book=book, status=status)
    db.execute("INSERT OR IGNORE INTO card_views (chat, sport, home, away, kickoff, created_at) "
               "VALUES (?,?,?,?,?,?)", (chat, sport, home, away, kickoff, _now()))
    db.commit()


# ------------------------------------------------------------------ итог
def _rows(db, v) -> list:
    return db.execute(
        "SELECT * FROM picks WHERE home=? AND away=? AND substr(kickoff,1,10)=? "
        "AND (source IN ('card','footy') OR (source='user' AND coupon_id IS NOT NULL)) "
        "ORDER BY source, id", (v["home"], v["away"], v["kickoff"][:10])).fetchall()


def _line(r) -> str:
    from .picks import _esc
    s = f"{MARK.get(r['result'], '•')} {_esc(r['bet'])}"
    if r["prob"]:
        s += f" · {r['prob'] * 100:.0f}%"
    if r["price"]:
        s += f" @ {r['price']:g}"
    return s


def render(db, v, rows) -> str:
    from .picks import _esc, ru
    title = f"{ru(v['home'])} — {ru(v['away'])}"
    st = db.execute("SELECT hg, ag, yc, rc, corners FROM match_stats WHERE home=? AND away=? "
                    "AND day=?", (v["home"], v["away"], v["kickoff"][:10])).fetchone()
    score = f" {st['hg']}:{st['ag']}" if st and st["hg"] is not None else ""
    out = [f"📋 <b>Итог: {_esc(title)}{score}</b>"]
    if st and (st["yc"] is not None or st["corners"] is not None):
        extra = []
        if st["yc"] is not None:
            extra.append(f"ж/к {st['yc'] + (st['rc'] or 0)}")
        if st["corners"] is not None:
            extra.append(f"угловых {st['corners']}")
        out.append("<i>" + ", ".join(extra) + "</i>")
    card = {r["status"]: r for r in rows if r["source"] == "card"}
    for k in ("TOP", "PRICE"):
        if k in card:
            out.append(f"{TITLES[k]}: {_line(card[k])}")
    adv = [r for r in rows if r["source"] == "footy" and r["status"] != "COMBO"]
    if adv:
        won = sum(1 for r in adv if r["result"] == 1)
        exp = sum(r["prob"] or 0 for r in adv)
        out.append(f"\n<b>Советы: {won} из {len(adv)}</b> (ждали ~{exp:.1f})")
        out += [_line(r) + (f" [{r['status']}]" if r["status"] else "") for r in adv]
    mine = [r for r in rows if r["source"] == "user"]
    if mine:
        out.append("\n<b>Твои ставки</b>")
        out += [_line(r) for r in mine]
    out.append("<i>Вся статистика — /mybets</i>")
    return "\n".join(out)


def run(db, send: Callable[[int, str], None], now: Optional[datetime] = None) -> int:
    """Прислать итоги сыгранных матчей, которые открывали в боте. Возвращает число сообщений."""
    now = now or datetime.now(timezone.utc)
    db.executescript(SCHEMA)
    sent = 0
    for v in db.execute("SELECT * FROM card_views WHERE sent_at IS NULL").fetchall():
        ko = _ko(v["kickoff"])
        key = (v["chat"], v["sport"], v["home"], v["away"], v["kickoff"])
        if ko is None or now - ko > timedelta(days=MAX_AGE_D):
            db.execute("UPDATE card_views SET sent_at='skip' WHERE chat=? AND sport=? AND home=? "
                       "AND away=? AND kickoff=?", key)
            continue
        if now < ko + timedelta(hours=WAIT_MIN_H):
            continue
        rows = _rows(db, v)
        ours = [r for r in rows if r["source"] in ("card", "footy")]
        if not ours:
            continue
        if any(r["result"] is None for r in ours) and now < ko + timedelta(hours=GIVE_UP_H):
            continue      # ещё не рассчитано — ждём
        # тот же матч мог открываться несколько раз (разный kickoff-формат) — один итог на чат
        dup = db.execute("SELECT 1 FROM card_views WHERE chat=? AND home=? AND away=? "
                         "AND substr(kickoff,1,10)=? AND sent_at IS NOT NULL AND sent_at!='skip'",
                         (v["chat"], v["home"], v["away"], v["kickoff"][:10])).fetchone()
        if not dup:
            try:
                send(v["chat"], render(db, v, rows))
                sent += 1
            except Exception as e:
                print(f"recap {v['chat']}: {e}")
                continue
        db.execute("UPDATE card_views SET sent_at=? WHERE chat=? AND sport=? AND home=? "
                   "AND away=? AND kickoff=?", (_now(),) + key)
    db.commit()
    return sent
