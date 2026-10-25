"""Составы вышли — перепроверка ставок (таймер watch, раз в 20 минут).

За LINEUP_FETCH_MIN минут до матча берём подтверждённые составы (API-Football,
бесплатно, 1 запрос на матч за проверку) для матчей, где есть открытые советы
бота (VALUE/PLAY/LEAN/COMBO) или твои ставки, и один раз пишем в Telegram:
кто из основы не в старте и за или против это каждой ставки.

Твои ставки записаны с датой без времени и по-русски — время и названия
берём у совета/«бумажной» ставки бота на тот же матч (без них матч пропускаем).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Sequence

FETCH_MIN = 75
SOURCES = ("footy", "user")
STATUSES = ("VALUE", "PLAY", "LEAN", "COMBO")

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
    """[{home, away, kickoff, legs: [row, ...]}] — матчи в окне FETCH_MIN минут."""
    from .coupon import team_score
    rows = db.execute("SELECT * FROM picks WHERE sport='football' AND result IS NULL "
                      "AND source IN ('footy','user','paper')").fetchall()
    timed = [r for r in rows if len(r["kickoff"] or "") > 10]
    out: Dict[tuple, dict] = {}
    for r in timed:
        t = _ko(r["kickoff"])
        if t is None or not now < t <= now + timedelta(minutes=FETCH_MIN):
            continue
        key = (r["home"], r["away"], r["kickoff"][:10])
        m = out.setdefault(key, {"home": r["home"], "away": r["away"],
                                 "kickoff": r["kickoff"], "legs": []})
        if r["source"] == "footy" and r["status"] in STATUSES:
            m["legs"].append(r)
    for r in rows:      # твои ноги: дата без времени, русские названия
        if r["source"] != "user" or len(r["kickoff"] or "") > 10:
            continue
        for (h, a, day), m in out.items():
            if day == (r["kickoff"] or "")[:10] and \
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
    """«⚠️ против ставки» / «👍 в пользу» / «" по составам и стороне ставки."""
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


def render(m: dict, sides: dict, now: datetime) -> str:
    from .picks import _esc, ru
    t = _ko(m["kickoff"])
    left = int((t - now).total_seconds() // 60) if t else 0
    out = [f"📋 <b>Составы вышли</b>: {_esc(ru(m['home']))} — {_esc(ru(m['away']))} "
           f"(через {left} мин)"]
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
    seen = set()
    for r in m["legs"]:
        who = "бот" if r["source"] == "footy" else "твоя"
        k = (who, r["bet"])
        if k in seen:
            continue
        seen.add(k)
        v = verdict(r["bet"], m["home"], m["away"], sides)
        out.append(f"• {who}: {_esc(r['bet'])}" + (f" @ {r['price']:g}" if r["price"] else "")
                   + (f" — {v}" if v else ""))
    out.append("<i>Кэф после составов часто уже сдвинулся — сверь перед ставкой.</i>")
    return "\n".join(out)


def run(db, send: Callable[[int, str], None], chats: Sequence[int], src=None,
        now: Optional[datetime] = None) -> int:
    """Один раз на матч, когда составы подтверждены. Возвращает число сообщений."""
    now = now or datetime.now(timezone.utc)
    db.executescript(SCHEMA)
    matches = due_matches(db, now)
    if not matches:
        return 0
    if src is None:
        import os
        if not os.environ.get("API_FOOTBALL_KEY"):
            return 0
        from .data.lineups import LineupSource
        src = LineupSource()
    sent = 0
    for m in matches:
        day = m["kickoff"][:10]
        if db.execute("SELECT 1 FROM lineup_alerts WHERE home=? AND away=? AND day=?",
                      (m["home"], m["away"], day)).fetchone():
            continue
        try:
            lu = src.for_match(m["home"], m["away"], m["kickoff"])
        except Exception as e:
            print(f"lineups {m['home']}-{m['away']}: {e}")
            continue
        if not lu:
            continue
        sides = {k: v.to_dict() for k, v in lu.items()}
        text = render(m, sides, now)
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
