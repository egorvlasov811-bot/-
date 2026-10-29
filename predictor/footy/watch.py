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


DRIFT_K = 0.8     # доля движения линии Пари, на которую сдвигаем честный шанс


def _pair(a, b) -> Optional[float]:
    return (1 / a) / (1 / a + 1 / b) if a and b else None


def implied(odds: dict, ref: dict) -> Optional[float]:
    """Вероятность исхода по линии конторы без маржи (для поправки на движение)."""
    k = ref.get("k")
    if k == "fb":
        from .data.rubk import price_for
        g, lab, side = ref["g"], ref["l"], ref.get("s")
        if g in ("1x2", "dc"):
            x = odds.get("1x2") or {}
            if not all(x.get(t) for t in ("home", "draw", "away")):
                return None
            tot = sum(1 / x[t] for t in ("home", "draw", "away"))
            q = {t: (1 / x[t]) / tot for t in ("home", "draw", "away")}
            if g == "1x2":
                return q["draw"] if lab == "Ничья" else q["home"] if lab.startswith("П1") else q["away"]
            return {"1X": q["home"] + q["draw"], "12": q["home"] + q["away"],
                    "X2": q["draw"] + q["away"]}.get(lab)
        if g == "btts":
            other = lab.replace("да", "нет") if lab.endswith("да") else lab.replace("нет", "да")
        elif lab.startswith(("ТБ", "ИТБ")):
            other = lab.replace("ТБ", "ТМ", 1)
        elif lab.startswith(("ТМ", "ИТМ")):
            other = lab.replace("ТМ", "ТБ", 1)
        else:
            return None
        return _pair(price_for(odds, g, lab, side), price_for(odds, g, other, side))
    if k == "us":
        from .us_ru import _price
        key = tuple(ref["key"])
        if key[0] == "ml":
            comp = ("ml", "away" if key[1] == "home" else "home")
        elif key[0] == "totals":
            comp = ("totals", "under" if key[1] == "over" else "over", key[2])
        elif key[0] in ("spreads", "regsp"):
            comp = (key[0], "away" if key[1] == "home" else "home", f"{-float(key[2]):g}")
        elif key[0] == "regtot":
            comp = ("regtot", "under" if key[1] == "over" else "over", key[2])
        elif key[0] == "team":
            comp = ("team", key[1], "under" if key[2] == "over" else "over", key[3])
        elif key[0] in ("reg1x2", "regdc"):     # осн. время: по тройке 1X2
            x = ((odds.get("reg") or {}).get("1x2")) or {}
            if not all(x.get(t) for t in ("home", "draw", "away")):
                return None
            tot = sum(1 / x[t] for t in ("home", "draw", "away"))
            q = {t: (1 / x[t]) / tot for t in ("home", "draw", "away")}
            if key[0] == "reg1x2":
                return q[key[1]]
            return {"1X": q["home"] + q["draw"], "12": q["home"] + q["away"],
                    "X2": q["draw"] + q["away"]}.get(key[1])
        else:
            return None
        return _pair(_price(odds, key), _price(odds, comp))
    return None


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
    if not xs:
        return None
    book, x = max(xs, key=lambda x: x[1])
    qb = row["qbook"] if "qbook" in row.keys() else None
    q = implied(odds.get(qb) or {}, ref) if ref.get("k") in ("fb", "us") and qb else None
    return book, x, q


def _record_signal(db, r, p: float, x: float, book: str, need: float) -> None:
    """Сигнал «Пари отстала» — в архив (source='signal'), чтобы разбор мерил, работает ли он."""
    from . import picks
    if db.execute("SELECT 1 FROM picks WHERE source='signal' AND home=? AND away=? AND bet=? "
                  "AND substr(kickoff,1,10)=?", (r["home"], r["away"], r["bet"],
                                                 (r["kickoff"] or "")[:10])).fetchone():
        return
    picks.add_pick(db, source="signal", sport=r["sport"] or "football", home=r["home"],
                   away=r["away"], kickoff=r["kickoff"], competition=r["competition"] or "",
                   bet=r["bet"], prob=p, need=need, price=x, book=book, status="LAG")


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
        book, x, q = fp
        gk_note = None
        if (r["sport"] or "") == "hockey":
            gk_note = _goalies(db, r, now)
            if gk_note == "cancel":
                continue
        # линия Пари сдвинулась с разбора — сдвигаем и честный шанс (рынок
        # двигается вместе; без этого «кэф вырос» часто = рынок ушёл против)
        drift = DRIFT_K * (q - r["q0"]) if q is not None and r["q0"] is not None else 0.0
        p = min(0.97, max(0.03, r["prob"] + drift))
        db.execute("UPDATE vbank_cands SET price=?, book=?, ev=(padj+?)*?-1 WHERE rowid=? AND used=0",
                   (x, book, drift, x, r["rowid"]))
        need = min_price(p)
        if x >= need and (r["alerted"] is None or x >= r["alerted"] + REALERT_STEP):
            db.execute("UPDATE vbank_cands SET alerted=? WHERE rowid=?", (x, r["rowid"]))
            hits.append({**dict(r), "prob": p, "drift": drift, "now": x, "book": book,
                         "need": need, "was": r["price"], "gk": gk_note})
            _record_signal(db, r, p, x, book, need)
    db.commit()
    return hits


_GK = None


def _goalies(db, r, now: datetime) -> Optional[str]:
    """НХЛ: сверка стартовых вратарей с теми, что были при разборе.
    Подтвердили другого — кандидат снимается ('cancel'): шанс считался не на того
    вратаря. Подтвердили тех же — банку можно ставить. Иначе — пометка в сигнале."""
    global _GK
    import json
    try:
        ref = json.loads(r["ref"] or "{}")
    except ValueError:
        return None
    if ref.get("conf"):
        return None
    try:
        if _GK is None:
            from .data.goalies import GoalieSource
            _GK = GoalieSource()
        ko = datetime.fromisoformat(r["kickoff"].replace("Z", "+00:00"))
        pair = _GK.for_game(r["home"], r["away"], (ko - timedelta(hours=6)).date())
    except Exception:
        pair = None
    if not pair or not all(g and g.confirmed for g in pair):
        return "вратари ещё не подтверждены"
    was = ref.get("gk") or [None, None]
    if any(w and g.name != w for w, g in zip(was, pair)):
        db.execute("UPDATE vbank_cands SET used=-1 WHERE rowid=? AND used=0", (r["rowid"],))
        print(f"watch: {r['home']} — {r['away']}: вратарь не тот, что при разборе — снято")
        return "cancel"
    ref["conf"] = True
    db.execute("UPDATE vbank_cands SET ref=? WHERE rowid=?", (json.dumps(ref), r["rowid"]))
    return None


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
                   + f", брать от {h['need']:.2f}, шанс {h['prob'] * 100:.0f}%"
                   + (f" (с поправкой на линию {h['drift'] * 100:+.0f} п.п.)"
                      if abs(h.get("drift") or 0) >= 0.005 else "")
                   + (f" — ⚠️ {h['gk']}" if h.get("gk") else ""))
    out.append(f"<i>шанс посчитан при разборе (последний: {hits[-1]['ts'][11:16] if hits[-1].get('ts') else '?'} UTC). "
               "Открой матч в боте перед ставкой — он обновит линию Pinnacle: "
               "контора могла поднять кэф, потому что рынок ушёл в другую сторону.</i>")
    return "\n".join(out)


def run(db, rubooks, send: Callable[[int, str], None], chats: Sequence[int],
        now: Optional[datetime] = None) -> int:
    hits = scan(db, rubooks, now)
    try:   # НХЛ: банк ставит, когда вратари подтвердились и кэф ещё в плюсе
        from . import vbank
        vbank.decide(db, now, sport="hockey")
    except Exception as e:
        print(f"vbank: {e}")
    try:   # составы вышли — перепроверка открытых советов и твоих ставок
        from . import lineup_watch
        lineup_watch.run(db, send, chats, now=now, rubooks=rubooks)
    except Exception as e:
        print(f"lineups: {e}")
    try:   # сыгранные матчи, которые открывали в боте — «📋 Итог матча»
        from . import match_recap
        match_recap.run(db, send, now)
    except Exception as e:
        print(f"recap: {e}")
    if hits:
        text = render(hits)
        for c in chats:
            try:
                send(c, text)
            except Exception as e:
                print(f"send {c}: {e}")
    return len(hits)
