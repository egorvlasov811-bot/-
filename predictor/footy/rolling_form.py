"""Rolling-форма команд NHL по ПЕРИОДАМ: окно последних N матчей (деф. 8).

Сезонная статистика размазывает тренд — считаем по последним матчам:
голы за/против в 1-м и 2-м периодах, частота прохода ИТБ 0.5 и Ф0 периода,
линейный наклон (растёт/падает/стабилен) и волатильность. Бросков по
периодам в данных нет — метрика опущена. Источник: nhl_results.hp1/ap1/…
(бэкфилл + вечерний settle) и nhl_snapshots (расписание). Только чтение БД.

Гейты по типу рынка — множители к МОДЕЛЬНОЙ оценке периодной ноги с
потолком ±8% (fair/Shin не трогаем): ИТБ команды усиливается при бэкапе/
B2B у соперника, ослабляется при подтверждённом стартере; фора команды
ослабляется при своём бэкапе; тотал периода — по темпу обеих и вратарям.
"""
from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import List, Optional

WINDOW = 8
GATE_CAP = 0.08
TREND_EPS = 0.02


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def _std(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _slope(xs):
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = (n - 1) / 2, sum(xs) / n
    den = sum((i - mx) ** 2 for i in range(n))
    return sum((i - mx) * (x - my) for i, x in enumerate(xs)) / den if den else 0.0


def _trend(slope):
    return "растёт" if slope > TREND_EPS else "падает" if slope < -TREND_EPS else "стабилен"


def _arrow(t):
    return {"растёт": "↑", "падает": "↓"}.get(t, "→")


def _series(db, team: str, window: int) -> List[dict]:
    rows = db.execute(
        "SELECT s.home, s.away, s.start, r.hp1, r.ap1, r.hp2, r.ap2 "
        "FROM nhl_results r "
        "JOIN (SELECT game_id, MAX(id) AS mid FROM nhl_snapshots GROUP BY game_id) g "
        "ON g.game_id = r.game_id JOIN nhl_snapshots s ON s.id = g.mid "
        "WHERE (s.home=? OR s.away=?) AND r.hp1 IS NOT NULL "
        "ORDER BY s.start DESC LIMIT ?", (team, team, window)).fetchall()
    out = []
    for r in reversed(rows):                    # хронологически
        home = r["home"] == team
        p1 = (r["hp1"], r["ap1"]) if home else (r["ap1"], r["hp1"])
        p2 = (r["hp2"], r["ap2"]) if home else (r["ap2"], r["hp2"])
        out.append({"start": r["start"], "1": p1, "2": p2})
    return out


def form(db, team: str, window: int = WINDOW) -> dict:
    games = _series(db, team, window)
    periods = {}
    for p in ("1", "2"):
        pairs = [g[p] for g in games if g[p][0] is not None and g[p][1] is not None]
        gf = [a for a, _ in pairs]
        ga = [b for _, b in pairs]
        itb = [1.0 if x > 0 else 0.0 for x in gf]
        f0 = [1.0 if a > b else 0.5 if a == b else 0.0 for a, b in pairs]
        sg = _slope(gf)
        periods[p] = {"n": len(pairs), "goals_for": _mean(gf),
                      "goals_against": _mean(ga), "itb05": _mean(itb),
                      "f0": _mean(f0), "slope_goals": round(sg, 3),
                      "trend_goals": _trend(sg), "trend_itb05": _trend(_slope(itb)),
                      "vol_goals": round(_std(gf), 3)}
    return {"team": team, "window": window, "n": len(games), "periods": periods}


def league_form(db, window: int = WINDOW) -> dict:
    teams = sorted({r[0] for r in db.execute(
        "SELECT home FROM nhl_snapshots UNION SELECT away FROM nhl_snapshots")})
    return {t: form(db, t, window) for t in teams}


def poisson_over(lam: Optional[float], point: float) -> Optional[float]:
    if lam is None or lam < 0:
        return None
    k = int(math.floor(point))
    cdf = sum(math.exp(-lam) * lam ** i / math.factorial(i) for i in range(k + 1))
    return min(1.0, max(0.0, 1 - cdf))


def _skellam_cover(lh: float, la: float, line: float) -> float:
    """P(разница + line > 0), возврат при ровно 0 — половина (азиатская фора)."""
    ph = [math.exp(-lh) * lh ** i / math.factorial(i) for i in range(11)]
    pa = [math.exp(-la) * la ** j / math.factorial(j) for j in range(11)]
    win = push = 0.0
    for i in range(11):
        for j in range(11):
            x = (i - j) + line
            if x > 0:
                win += ph[i] * pa[j]
            elif x == 0:
                push += ph[i] * pa[j]
    return min(1.0, win + 0.5 * push)


def _goalie_backup(db, home: str, away: str, start: str, team: str) -> Optional[bool]:
    """Бэкап/не подтверждён — по снимку предстоящего матча (g_confirmed)."""
    r = db.execute("SELECT g_home, g_away, g_confirmed FROM nhl_snapshots "
                   "WHERE home=? AND away=? ORDER BY id DESC LIMIT 1",
                   (home, away)).fetchone()
    if r is None or not r["g_home"] or not r["g_away"]:
        return None
    return not bool(r["g_confirmed"])


def _b2b(db, team: str, start: str) -> bool:
    try:
        day = datetime.fromisoformat(start.replace("Z", "+00:00")).date()
    except ValueError:
        return False
    prev = (day - timedelta(days=1)).isoformat()
    r = db.execute("SELECT 1 FROM nhl_snapshots WHERE (home=? OR away=?) "
                   "AND substr(start,1,10)=? LIMIT 1", (team, team, prev)).fetchone()
    return r is not None


def _parse_leg(leg: dict, home: str, away: str):
    """(kind, period, team, ou, point) из ноги extra_lines/nhl_lines ptot."""
    market, side = leg["market"], leg["side"]
    point = float(leg["point"] or 0)
    if market.startswith("team_totals_p"):
        team, ou = side.split("_", 1)
        return "itb", market[-1], (home if team == "team1" else away), ou, point
    if market.startswith("spreads_p"):
        return "sp", market[-1], (home if side == "home" else away), "", point
    if market.startswith("totals_p"):
        return "ptot", market[-1], None, side, point
    if market == "ptot":                        # nhl_lines: side «1_over»
        p, ou = side.split("_", 1)
        return "ptot", p, None, ou, point
    return None


def leg_estimate(db, leg: dict, home: str, away: str, window: int = WINDOW) -> Optional[dict]:
    """Модельная оценка периодной ноги из rolling-окна + гейты (±8%).
    Отдельно от fair/Shin: base → adj, список сработавших гейтов, тренд."""
    parsed = _parse_leg(leg, home, away)
    if parsed is None:
        return None
    kind, period, team, ou, point = parsed
    fh = form(db, home, window)["periods"].get(period)
    fa = form(db, away, window)["periods"].get(period)
    if not fh or not fa or not fh["n"] or not fa["n"]:
        return None
    gates: List[str] = []
    mult = 1.0
    if kind == "itb":
        f = fh if team == home else fa
        base = poisson_over(f["goals_for"], point)
        if base is None:
            return None
        if ou == "under":
            base = 1 - base
        opp = away if team == home else home
        bk = _goalie_backup(db, home, away, leg.get("start", ""), opp)
        if bk:
            mult += 0.08
            gates.append(f"вратарь соперника бэкап/не подтверждён (+8%)")
        elif bk is False:
            mult -= 0.04
            gates.append("вратарь соперника подтверждён (−4%)")
        if _b2b(db, opp, leg.get("start", "")):
            mult += 0.04
            gates.append("соперник B2B (+4%)")
        trend = f["trend_itb05"] if ou == "over" else f["trend_goals"]
        n = f["n"]
    elif kind == "sp":
        f = fh if team == home else fa
        opp_f = fa if team == home else fh
        lh, la = f["goals_for"], opp_f["goals_for"]
        if lh is None or la is None:
            return None
        line = point if team == home else -point
        base = _skellam_cover(lh, la, line)
        bk_own = _goalie_backup(db, home, away, leg.get("start", ""), team)
        bk_opp = _goalie_backup(db, home, away, leg.get("start", ""),
                                away if team == home else home)
        if bk_own:
            mult -= 0.08
            gates.append("свой вратарь бэкап/не подтверждён (−8%)")
        if bk_opp:
            mult += 0.08
            gates.append("вратарь соперника бэкап (+8%)")
        trend = f["trend_goals"]
        n = f["n"]
    else:                                       # ptot
        lh, la = fh["goals_for"], fa["goals_for"]
        if lh is None or la is None:
            return None
        base = poisson_over(lh + la, point)
        if ou == "under":
            base = 1 - base
        tempo = (lh + la) - 2.0                 # темп обеих против базы ~2 гола/период
        mult += max(-0.04, min(0.04, tempo * 0.04))
        gates.append(f"темп обеих {lh + la:.2f} гола/период ({tempo * 0.04:+.0%})")
        bks = [_goalie_backup(db, home, away, leg.get("start", ""), t)
               for t in (home, away)]
        if all(bks):
            mult += 0.08
            gates.append("оба вратаря бэкапы (+8%)")
        elif bks.count(False) == 2:
            mult -= 0.04
            gates.append("оба вратаря подтверждены (−4%)")
        trend = fh["trend_goals"]
        n = min(fh["n"], fa["n"])
    mult = max(1 - GATE_CAP, min(1 + GATE_CAP, mult))
    adj = min(0.99, max(0.01, base * mult))
    ru = leg.get("ru")
    return {"base": round(base, 4), "adj": round(adj, 4),
            "mult": round(mult, 3), "gates": gates, "window": n,
            "trend": _arrow(trend), "ev": round(adj * ru - 1, 4) if ru else None}


def annotate(legs: List[dict], db, home: str, away: str,
             window: int = WINDOW) -> List[dict]:
    """payload «основание: окно N матчей, тренд ↑» + гейты; fair не трогаем."""
    for leg in legs:
        try:
            est = leg_estimate(db, leg, home, away, window)
        except Exception:
            est = None
        if est:
            leg["rolling"] = est
    return legs


def render_form(f: dict) -> str:
    lines = [f"📈 {f['team']}: окно {f['window']} матчей (в форме {f['n']})"]
    for p, m in f["periods"].items():
        if not m["n"]:
            lines.append(f"  {p}-й период: недостаточно данных (N={m['n']})")
            continue
        fmt = lambda x: "—" if x is None else f"{x:.2f}"
        lines.append(f"  {p}-й период: голы {fmt(m['goals_for'])}:{fmt(m['goals_against'])} · "
                     f"ИТБ 0.5 {fmt(m['itb05'])} · Ф0 {fmt(m['f0'])} · "
                     f"тренд {m['trend_goals']} {_arrow(m['trend_goals'])} · "
                     f"волатильность {fmt(m['vol_goals'])} · n={m['n']}")
    return "\n".join(lines)
