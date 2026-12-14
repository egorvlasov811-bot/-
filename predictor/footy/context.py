"""Контекст матча: отдых, очные встречи, положение в таблице.

Считается из локальной истории (hist/), без сети. Для карточек НХЛ/НБА/ЛЧ —
как факты в разбор (не поправки к вероятности): в модель попадает только то,
что проверено walk-forward на истории (дисциплина README).
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional


def _score(g):
    for a, b in (("hs", "as_"), ("hg", "ag")):
        x, y = getattr(g, a, None), getattr(g, b, None)
        if x is not None and y is not None:
            return int(x), int(y)
    return None


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def rest_days(games, team: str, before_iso: str) -> Optional[int]:
    """Сколько дн. назад команда сыграла последний матч (None — нет истории)."""
    played = [g for g in games
              if team in (g.home, g.away) and _score(g) and g.start < before_iso]
    if not played:
        return None
    last = max(played, key=lambda g: g.start)
    return max(0, (_dt(before_iso).date() - _dt(last.start).date()).days)


def h2h(games, a: str, b: str, limit: int = 5) -> Optional[dict]:
    """Очные встречи a против b, последние limit, от лица a."""
    ms = [g for g in games if {g.home, g.away} == {a, b} and _score(g)]
    if not ms:
        return None
    ms.sort(key=lambda g: g.start)
    ms = ms[-limit:]
    w = d_ = l = gf = ga = 0
    for g in ms:
        hs, as_ = _score(g)
        f, c = (hs, as_) if g.home == a else (as_, hs)
        gf += f
        ga += c
        w += f > c
        d_ += f == c
        l += f < c
    return {"n": len(ms), "w": w, "d": d_, "l": l,
            "gf": gf / len(ms), "ga": ga / len(ms)}


def standing(games, team: str, before_iso: str, win_pts: int = 2,
             draw_pts: int = 1) -> Optional[dict]:
    """Положение в таблице на дату: место, число команд, доля очков."""
    pts: dict = {}
    for g in games:
        if g.start >= before_iso:
            continue
        s = _score(g)
        if not s:
            continue
        hs, as_ = s
        pts.setdefault(g.home, [0, 0])
        pts.setdefault(g.away, [0, 0])
        if g.home == team or g.away == team:
            mine, opp = (hs, as_) if g.home == team else (as_, hs)
            me = pts[team]
            me[1] += 1
            if mine > opp:
                me[0] += win_pts
            elif mine == opp:
                me[0] += draw_pts
            elif getattr(g, "last_period", None) in ("OT", "SO") and win_pts == 2:
                me[0] += 1          # очко за овертайм-поражение НХЛ
    if team not in pts:
        return None
    n = len(pts)
    p, gms = pts[team]
    max_pts = win_pts * gms
    better = sum(1 for t, (pp, gg) in pts.items() if t != team and pp > p)
    return {"pos": better + 1, "n": n, "pct": p / max_pts if max_pts else 0.0}


def game_context(games, home: str, away: str, before_iso: str,
                 win_pts: int = 2, draw_pts: int = 1) -> List[str]:
    """Строки контекста для карточки. [] — данных нет."""
    out: List[str] = []
    short = lambda s: s.split()[-1] if " " in s else s   # короткое имя команды
    rh, ra = rest_days(games, home, before_iso), rest_days(games, away, before_iso)
    if rh is not None and ra is not None:
        line = f"📅 отдых: {short(home)} {rh} дн · {short(away)} {ra} дн"
        if min(rh, ra) <= 1:
            line += " (back-to-back)"
        if max(rh, ra) >= 7:
            line += " (давно не играли — ритм?)"
        out.append(line)
    hh = h2h(games, home, away)
    if hh and hh["n"] >= 2:
        out.append(f"⚔️ очные ({hh['n']}): {short(home)} {hh['w']}-{hh['d']}-{hh['l']} "
                   f"· голы {hh['gf']:.1f}:{hh['ga']:.1f}")
    sh, sa = (standing(games, home, before_iso, win_pts, draw_pts),
              standing(games, away, before_iso, win_pts, draw_pts))
    if sh and sa:
        out.append(f"📋 таблица: {short(home)} {sh['pos']}/{sh['n']} ({sh['pct']:.0%}) · "
                   f"{short(away)} {sa['pos']}/{sa['n']} ({sa['pct']:.0%})")
    return out
