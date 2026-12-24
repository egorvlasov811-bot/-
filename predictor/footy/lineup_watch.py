"""Перед матчем: составы/вратари + свежий кэф Пари по открытым ставкам (таймер watch).

За FETCH_MIN минут до начала таймер (раз в 20 минут) смотрит матчи, где есть
открытые советы бота (VALUE/PLAY/LEAN/COMBO) или твои ставки, и ОДИН раз пишет
в Telegram, когда:
  * футбол — подтверждены составы (API-Football: кто из основы не в старте);
  * НХЛ — подтверждены оба вратаря (DailyFaceoff);
  * или до матча осталось LAST_CALL_MIN минут, а подтверждения всё нет.
В сообщении по каждой ставке: кэф Пари сейчас против кэфа при совете, шанс,
сколько ставка даёт или теряет по нынешнему кэфу и вердикт (ставить / нет).
Кредиты The Odds API не тратит: шанс — тот, что был при совете.

Твои ставки записаны с датой без времени — время берём у совета бота на тот
же матч (без него матч пропускаем).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Sequence

FETCH_MIN = 75
LAST_CALL_MIN = 40
PLAY_EV = -0.02          # как 🟡 МОЖНО: потеря не больше маржи Пари
STATUSES = ("VALUE", "PLAY", "LEAN")     # комбо в линии Пари не найти — не проверяем

SCHEMA = """
CREATE TABLE IF NOT EXISTS lineup_alerts (
  home TEXT, away TEXT, day TEXT, ts TEXT, PRIMARY KEY (home, away, day)
);
"""


def _ko(s: str) -> Optional[datetime]:
    try:
        t = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def due_matches(db, now: datetime) -> List[dict]:
    """[{sport, home, away, kickoff, legs: [row, ...]}] — матчи в окне FETCH_MIN минут."""
    from .coupon import team_score
    rows = db.execute("SELECT * FROM picks WHERE sport IN ('football','hockey') AND result IS NULL "
                      "AND source IN ('footy','user','paper')").fetchall()
    out: Dict[tuple, dict] = {}

    def same(m, r):   # мои советы из чата — по-русски, разборы бота — по-английски
        return m["sport"] == r["sport"] and (_ko(m["kickoff"]) - _ko(r["kickoff"])).total_seconds() \
            == 0 and min(team_score(r["home"], m["home"]),       # (русский текст, англ. название)
                         team_score(r["away"], m["away"])) >= 0.6
    # английские названия — первыми: по ним ищутся составы и вратари
    timed = sorted((r for r in rows if len(r["kickoff"] or "") > 10),
                   key=lambda r: not (r["home"].isascii() and r["away"].isascii()))
    for r in timed:
        t = _ko(r["kickoff"])
        if t is None or not now < t <= now + timedelta(minutes=FETCH_MIN):
            continue
        m = next((x for x in out.values() if same(x, r)), None)
        if m is None:
            m = out.setdefault((r["home"], r["away"], r["kickoff"][:10]),
                               {"sport": r["sport"], "home": r["home"], "away": r["away"],
                                "kickoff": r["kickoff"], "legs": []})
        if r["source"] == "footy" and r["status"] in STATUSES:
            m["legs"].append(r)
    for r in rows:      # твои ноги: дата без времени
        if r["source"] != "user" or len(r["kickoff"] or "") > 10:
            continue
        for (h, a, day), m in out.items():
            if day == (r["kickoff"] or "")[:10] and m["sport"] == r["sport"] and \
                    min(team_score(r["home"], h), team_score(r["away"], a)) >= 0.6:
                m["legs"].append(r)
                break
    return [m for m in out.values() if m["legs"]]


def bet_side(bet: str) -> Optional[str]:
    """На чью атаку/результат опирается ставка: home / away / goals / None."""
    t = bet.lower().replace("ё", "е")
    if re.search(r"ж/к|карт|углов", t):
        return None
    if re.search(r"\bп1\b|^1x\b|^1х\b|ф1|ит[бм]?\s*1|\bит[бм]1", t):
        return "home"
    if re.search(r"\bп2\b|^x2\b|^х2\b|ф2|ит[бм]?\s*2|\bит[бм]2", t):
        return "away"
    if re.search(r"\bтб\b|тб\s|обе забьют\s*(да)?$", t):
        return "goals"
    return None


def verdict(bet: str, home: str, away: str, sides: dict) -> str:
    """Составы против ставки: «⚠️ против» / «👍 в пользу» / «👌 не мешают» / ''."""
    from .coupon import _side_in
    side = bet_side(bet)
    if side is None and re.search(r"не проигр|побед|выигр", bet.lower()):
        side = _side_in(bet, {"home": home, "away": away})     # «Арсенал не проиграет»
    rot = {s: (sides.get(s) or {}).get("rotation") for s in ("home", "away")}
    if side in ("home", "away"):
        other = "away" if side == "home" else "home"
        if rot[side]:
            return "⚠️ против ставки: ротация у твоей стороны"
        if rot[other]:
            return "👍 в пользу ставки: ротация у соперника"
        return "👌 составы ставке не мешают"
    if side == "goals":
        if rot["home"] or rot["away"]:
            return "⚠️ голов может быть меньше: ротация в атаке"
        return "👌 основа на месте"
    return ""


# ------------------------------------------------------------------ кэф Пари сейчас
def pari_event(rubooks, m: dict) -> Optional[dict]:
    """Матч в линии Пари как событие песочницы (для поиска исхода по строке ставки)."""
    if rubooks is None:
        return None
    from .coupon import team_score
    try:
        evs = rubooks.events("pari") if m["sport"] == "football" else \
            rubooks.us_events("pari", m["sport"])
    except Exception:
        return None
    ko = _ko(m["kickoff"])

    def pick(evs):
        best, best_s = None, 0.0
        for e in evs:
            if ko is not None and abs((e.start - ko).total_seconds()) > 3 * 3600:
                continue
            s = min(team_score(e.home, m["home"]), team_score(e.away, m["away"]))
            if s > best_s:
                best, best_s = e, s
        return best if best_s >= 0.6 else None

    best = pick(evs)
    if best is None and m["sport"] == "hockey":
        try:   # КХЛ: те же коды исходов, отдельная лига в линии Пари
            best = pick(rubooks.us_events("pari", "khl"))
        except Exception:
            pass
    if best is None:
        return None
    if m["sport"] == "hockey" and best.odds.get("eid"):
        try:   # инд. тоталы НХЛ — только в росписи матча
            rubooks._add_team_totals("pari", best.odds)
        except Exception:
            pass
    return {"sport": m["sport"], "home": best.home, "away": best.away, "odds": best.odds}


def price_now(ev: Optional[dict], bet: str, home: str = "", away: str = "") -> Optional[float]:
    """Кэф Пари на ставку; англ. названия команд в ставке («Фора Boston Bruins -1.5»)
    подменяются названиями Пари («Бостон»)."""
    if ev is None:
        return None
    from .sandbox import _find_outcome
    x = _find_outcome(ev, bet)
    if x is None and (home or away):
        b = bet
        for mine, theirs in ((home, ev["home"]), (away, ev["away"])):
            if mine and mine in b:
                b = b.replace(mine, theirs)
        if b != bet:
            x = _find_outcome(ev, b)
    return x["price"] if x else None


def price_line(r, now_price: Optional[float]) -> str:
    """«Пари 1.38 (было 1.40) · шанс 72% · −0.6% → ✅ ставь»."""
    p = r["prob"]
    was = r["price"]
    if now_price is None:
        return "в линии Пари не нашёл — сверь сам" + (f", брать от {1 / p:.2f}" if p else "")
    s = f"Пари {now_price:.2f}" + (f" (было {was:.2f})" if was and abs(was - now_price) > 1e-9 else "")
    if not p:
        return s
    ev = p * now_price - 1
    mark = "✅ ставь" if ev >= 0.01 else "🟡 можно, одинаром" if ev >= PLAY_EV else \
        f"❌ не ставь — нужно от {(1 + PLAY_EV) / p:.2f}"
    return f"{s} · шанс {p * 100:.0f}% · {ev * 100:+.1f}% → {mark}"


# ------------------------------------------------------------------ вратари НХЛ
def goalie_info(src, m: dict) -> Optional[dict]:
    """{'confirmed': bool, 'text': 'Сорокин ✅ · Оттингер (прогноз)'} или None."""
    from .coupon import team_score
    ko = _ko(m["kickoff"])
    if ko is None:
        return None
    day = (ko - timedelta(hours=6)).date()       # дата NHL — по восточному времени
    try:
        games = src.day(day)
    except Exception:
        return None
    best, best_s = None, 0.0
    for (h, a), pair in games.items():
        s = min(team_score(m["home"], h), team_score(m["away"], a))
        if s > best_s:
            best, best_s = pair, s
    if best is None or best_s < 0.6:
        return None
    names = [f"{g.name} {'✅' if g.confirmed else '(прогноз)'}" if g else "?" for g in best]
    return {"confirmed": all(g and g.confirmed for g in best), "text": " · ".join(names)}


# ------------------------------------------------------------------ сообщение
def render(m: dict, now: datetime, sides: Optional[dict] = None,
           goalies: Optional[dict] = None, ev=None) -> str:
    from .picks import _esc, ru
    t = _ko(m["kickoff"])
    left = int((t - now).total_seconds() // 60) if t else 0
    icon = "🏒" if m["sport"] == "hockey" else "⚽"
    title = "Составы вышли" if sides else "Вратари подтверждены" if goalies and \
        goalies["confirmed"] else "Перед матчем"
    out = [f"{icon} <b>{title}</b>: {_esc(ru(m['home']))} — {_esc(ru(m['away']))} "
           f"(через {left} мин)"]
    if sides:
        src = sorted({x for sd in ("home", "away") for x in (sides.get(sd) or {}).get("sources") or []},
                     key=lambda x: x.startswith("основа"))
        if src:
            out.append(f"<i>источники: {_esc(', '.join(src))}</i>")
        for side in ("home", "away"):
            for n in (sides.get(side) or {}).get("notes") or []:
                out.append(f"⚠️ {_esc(ru(m[side]))}: {_esc(n)}")
        for side in ("home", "away"):
            s = sides.get(side) or {}
            miss = s.get("missing") or []
            name = _esc(ru(m[side]))
            if miss:
                names = ", ".join(x["name"] + (f" ({x['share'] * 100:.0f}% атаки)"
                                               if x.get("share", 0) >= 0.1 else "")
                                  for x in miss[:5])
                out.append(f"🔄 {name}: нет в старте {_esc(names)}"
                           + (" — <b>ротация</b>" if s.get("rotation") else ""))
            elif s.get("known"):
                out.append(f"👌 {name}: основа на месте")
            else:
                out.append(f"• {name}: основу сравнить не с чем (не топ-5 лига)")
    elif m["sport"] == "football":
        out.append("📋 Составов пока нет — проверка по кэфу")
    if m["sport"] == "football":
        try:   # усталость, ротация перед еврокубком (флаги, шанс не меняем)
            from . import motivation
            for f in motivation.flags(m):
                out.append(f"🧠 {_esc(f['text'])}")
        except Exception as e:
            print(f"motivation: {e}")
    if goalies:
        out.append(f"🥅 {_esc(goalies['text'])}"
                   + ("" if goalies["confirmed"] else " — не все подтверждены, шанс считан на прогноз"))
    seen = set()
    for r in m["legs"]:
        who = "бот" if r["source"] == "footy" else "твоя"
        k = (who, r["bet"])
        if k in seen:
            continue
        seen.add(k)
        v = verdict(r["bet"], m["home"], m["away"], sides) if sides else ""
        out.append(f"• {who}: <b>{_esc(r['bet'])}</b>" + (f" — {v}" if v else ""))
        out.append("   " + _esc(price_line(r, price_now(ev, r["bet"], r["home"], r["away"]))))
    out.append("<i>Шанс — с момента совета; ротация или чужой вратарь его меняют — "
               "тогда лучше пропустить.</i>")
    return "\n".join(out)


def run(db, send: Callable[[int, str], None], chats: Sequence[int], src=None,
        now: Optional[datetime] = None, rubooks=None, goalies_src=None) -> int:
    """Один раз на матч: составы/вратари подтверждены или осталось LAST_CALL_MIN минут."""
    import os
    now = now or datetime.now(timezone.utc)
    db.executescript(SCHEMA)
    sent = 0
    for m in due_matches(db, now):
        day = m["kickoff"][:10]
        if db.execute("SELECT 1 FROM lineup_alerts WHERE home=? AND away=? AND day=?",
                      (m["home"], m["away"], day)).fetchone():
            continue
        left = (_ko(m["kickoff"]) - now).total_seconds() / 60
        sides = goalies = None
        if m["sport"] == "football":
            if src is None:            # без ключа API-Football — составы из ESPN
                from .data.lineups import LineupSource
                src = LineupSource()
            if src is not None:
                try:
                    lu = src.for_match(m["home"], m["away"], m["kickoff"])
                except Exception as e:
                    print(f"lineups {m['home']}-{m['away']}: {e}")
                    lu = None
                if lu:
                    sides = {k: v.to_dict() for k, v in lu.items()}
            ready = sides is not None
        else:
            if goalies_src is None:
                from .data.goalies import GoalieSource
                goalies_src = GoalieSource()
            goalies = goalie_info(goalies_src, m)
            ready = bool(goalies and goalies["confirmed"])
        if not ready and left > LAST_CALL_MIN:
            continue
        ev = pari_event(rubooks, m)
        text = render(m, now, sides, goalies, ev)
        for r in m["legs"]:      # кэф Пари перед стартом — для CLV в разборе
            try:
                x = price_now(ev, r["bet"], r["home"], r["away"])
                if not x and (r.get("sport") or "") in ("basketball", "nba"):
                    # Pari не дал цену (NBA вне окна) — closing из us_odds
                    from . import picks as pk
                    x = pk.resolve_close_us(db, r)
                if x:
                    db.execute("UPDATE picks SET close_price=? WHERE id=?", (x, r["id"]))
            except Exception:
                pass
        for c in chats:
            try:
                send(c, text)
            except Exception as e:
                print(f"send {c}: {e}")
        db.execute("INSERT OR IGNORE INTO lineup_alerts VALUES (?,?,?,?)",
                   (m["home"], m["away"], day, now.isoformat(timespec="seconds")))
        db.commit()
        sent += 1
    return sent
