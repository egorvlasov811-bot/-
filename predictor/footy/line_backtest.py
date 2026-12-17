"""Снимочный бэктест линий NHL/NBA: был ли edge в данных вообще.

Для каждого исторического снимка (nhl_snapshots/nba_snapshots + *_lines):
честная линия Pinnacle уже посчитана при записи снимка (fair, vig-removed),
сравниваем с ценой Пари (ru). Наблюдение = снимок × исход. Value — EV ≥ порога
(деф. +3%). Гипотетическая ставка рассчитывается по фактическому счёту из
nhl_results/nba_results (hockey_journal.outcome / basketball_journal.outcome).
Никаких реальных ставок и подглядывания в будущее: fair берётся на момент
снимка, исход — только финальный счёт. Production-логику не трогает.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

TABLES = {"nhl": ("nhl_snapshots", "nhl_lines", "nhl_results"),
          "nba": ("nba_snapshots", "nba_lines", "nba_results")}
PERIOD_TEAM_MIN_N = 30


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _outcome(sport, market, side, point, r):
    if sport == "nhl":
        from . import hockey_journal as hj
        return hj.outcome(market, side, point or "", r["hg"], r["ag"],
                          r.get("last_period"),
                          periods=(r.get("p1"), r.get("p2"), r.get("p3")),
                          team_periods=(r.get("hp1"), r.get("ap1"), r.get("hp2"),
                                        r.get("ap2"), r.get("hp3"), r.get("ap3")))
    from . import basketball_journal as bj
    return bj.outcome(market, side, point or "", r["hs"], r["as_"])


def period_team_stats(db, days: int = 30, now: Optional[datetime] = None) -> list:
    """Периодные рынки (extra_lines) против факта — голы по командам и
    периодам из nhl_results. Когорты: ИТБ хозяева/гости × p1/p2 (точка ≥0.5),
    «ИТБ 0.5 p1» (обе команды, точка 0.5) и «Ф0 p1» (spreads_p1, точка 0).
    model=mean(fair), market=mean(1/ru), fact=winrate по сыгранным.
    game_id extra_lines — id The Odds API, матч ищем в nhl_snapshots по
    названиям и времени старта (±3 ч)."""
    from . import teams
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    try:
        rows = db.execute(
            "SELECT * FROM extra_lines WHERE sport='hockey' AND "
            "market IN ('team_totals_p1','team_totals_p2','spreads_p1') "
            "AND taken_at >= ?", (since,)).fetchall()
        snaps = db.execute("SELECT game_id, home, away, start FROM nhl_snapshots").fetchall()
        results = {r["game_id"]: dict(r) for r in db.execute("SELECT * FROM nhl_results")}
    except sqlite3.OperationalError:
        return []
    keys = [("1", "team1"), ("1", "team2"), ("2", "team1"), ("2", "team2"),
            ("05", "1"), ("f0", "1")]
    cohorts = {k: {"n": 0, "decided": 0, "won": 0, "fair": [], "impl": []}
               for k in keys}
    for r in rows:
        try:
            point = float(r["point"])
            ko = _parse(r["start"])
        except (TypeError, ValueError):
            continue
        market, side = r["market"], r["side"]
        targets = []
        if market.startswith("team_totals") and side.endswith("_over") and point >= 0.5:
            targets.append((market[-1], side.split("_", 1)[0]))
            if market == "team_totals_p1" and point == 0.5:
                targets.append(("05", "1"))
        elif market == "spreads_p1" and point == 0:
            targets.append(("f0", "1"))
        if not targets:
            continue
        cands = {(s["home"], s["away"]): s for s in snaps
                 if abs((_parse(s["start"]) - ko).total_seconds()) <= 3 * 3600}
        g = teams.match_pair(r["home"], r["away"], cands)
        if g is None:
            continue
        res = results.get(g["game_id"])
        o = _outcome("nhl", market, side, r["point"], res) if res else None
        for key in targets:
            c = cohorts[key]
            c["n"] += 1
            if r["fair"]:
                c["fair"].append(r["fair"])
            if r["ru"]:
                c["impl"].append(1 / r["ru"])
            if o in (1, -1):
                c["decided"] += 1
                c["won"] += 1 if o == 1 else 0
    labels = {("1", "team1"): "ИТБ хозяев 1-й период",
              ("1", "team2"): "ИТБ гостей 1-й период",
              ("2", "team1"): "ИТБ хозяев 2-й период",
              ("2", "team2"): "ИТБ гостей 2-й период",
              ("05", "1"): "ИТБ 0.5 p1", ("f0", "1"): "Ф0 p1"}
    out = []
    for key in keys:
        c = cohorts[key]
        mean = lambda xs: sum(xs) / len(xs) if xs else None
        out.append({"label": labels[key], "n": c["n"], "decided": c["decided"],
                    "model": mean(c["fair"]), "market": mean(c["impl"]),
                    "fact": c["won"] / c["decided"] if c["decided"] else None})
    return out


def run(db, days: int = 30, sport: str = "nhl", min_ev: float = 0.03,
        now: Optional[datetime] = None) -> dict:
    if sport not in TABLES:
        raise ValueError(f"спорт только nhl|nba: {sport}")
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    s_t, l_t, r_t = TABLES[sport]
    rows = db.execute(
        f"SELECT l.game_id, l.market, l.side, l.point, l.fair, l.ru, "
        f"s.taken_at, s.home, s.away FROM {l_t} l JOIN {s_t} s ON s.id = l.snapshot_id "
        f"WHERE l.ru IS NOT NULL AND l.fair IS NOT NULL AND l.fair > 0 "
        f"AND s.taken_at >= ?", (since,)).fetchall()
    try:
        results = {r["game_id"]: dict(r) for r in db.execute(f"SELECT * FROM {r_t}")}
    except Exception:
        results = {}

    n_obs, sum_ev = 0, 0.0
    value = []
    bets = []                     # уникальные исходы: первая value-котировка
    seen_legs = set()
    by_market: dict = {}
    games = set()
    rows = sorted(rows, key=lambda r: r["taken_at"])
    for r in rows:
        ev = r["fair"] * r["ru"] - 1
        n_obs += 1
        sum_ev += ev
        games.add(r["game_id"])
        if ev < min_ev:
            continue
        res = results.get(r["game_id"])
        o = _outcome(sport, r["market"], r["side"], r["point"], res) if res else None
        value.append({"game_id": r["game_id"], "home": r["home"], "away": r["away"],
                      "market": r["market"], "side": r["side"], "point": r["point"],
                      "taken_at": r["taken_at"], "price": r["ru"], "fair": r["fair"],
                      "ev": ev, "result": o})
        leg = (r["game_id"], r["market"], r["side"], r["point"])
        if leg in seen_legs:
            continue              # один исход — одна гипотетическая ставка
        seen_legs.add(leg)
        bets.append(value[-1])
        m = by_market.setdefault(r["market"], {"n": 0, "w": 0, "l": 0, "void": 0,
                                               "ev_sum": 0.0, "pnl": 0.0})
        m["n"] += 1
        m["ev_sum"] += ev
        if o == 1:
            m["w"] += 1
            m["pnl"] += r["ru"] - 1
        elif o == -1:
            m["l"] += 1
            m["pnl"] -= 1
        elif o == 0:
            m["void"] += 1

    decided = [v for v in bets if v["result"] in (1, -1)]
    won = sum(1 for v in decided if v["result"] == 1)
    pnl = sum((v["price"] - 1) if v["result"] == 1 else -1 for v in decided)
    for m in by_market.values():
        dec = m["w"] + m["l"]
        m["winrate"] = m["w"] / dec if dec else None
        m["roi"] = m["pnl"] / dec if dec else None
        m["avg_ev"] = m["ev_sum"] / m["n"]
    return {"sport": sport, "days": days, "min_ev": min_ev,
            "snapshots_obs": n_obs, "games": len(games),
            "avg_ev_all": sum_ev / n_obs if n_obs else None,
            "value_n": len(value), "bets_n": len(bets),
            "value_avg_ev": sum(v["ev"] for v in value) / len(value) if value else None,
            "value_decided": len(decided), "value_won": won,
            "value_lost": len(decided) - won,
            "value_void": sum(1 for v in bets if v["result"] == 0),
            "value_unknown": sum(1 for v in bets if v["result"] is None),
            "winrate": won / len(decided) if decided else None,
            "roi": pnl / len(decided) if decided else None,
            "pnl_units": round(pnl, 2),
            "by_market": by_market, "bets": bets,
            "period_teams": period_team_stats(db, days, now) if sport == "nhl" else []}


def render(rep: dict) -> str:
    pct = lambda x: "—" if x is None else f"{x * 100:.1f}%"
    lines = [f"📉 СНИМОЧНЫЙ БЭКТЕСТ {rep['sport'].upper()} за {rep['days']} дн. "
             f"(порог value EV ≥ {rep['min_ev'] * 100:.0f}%)",
             f"Наблюдений (снимок × исход): {rep['snapshots_obs']} · матчей: {rep['games']} · "
             f"средний EV всех: {pct(rep['avg_ev_all'])}",
             f"Value ≥ {rep['min_ev'] * 100:.0f}%: {rep['value_n']} наблюдений · "
             f"средний EV value: {pct(rep['value_avg_ev'])}"]
    if rep["value_decided"]:
        lines.append(f"Если бы ставили (по одной ставке на исход, первый снимок): "
                     f"{rep['value_won']}–{rep['value_lost']} "
                     f"(winrate {pct(rep['winrate'])}) · ROI {pct(rep['roi'])} · "
                     f"P&L {rep['pnl_units']:+.2f} ед. на {rep['value_decided']} ставок "
                     f"(уникальных исходов: {rep['bets_n']})")
    else:
        lines.append("Рассчитанных value-ставок нет (нет финальных счётов).")
    if rep["value_void"] or rep["value_unknown"]:
        lines.append(f"Возвраты: {rep['value_void']} · без результата: {rep['value_unknown']}")
    if rep["by_market"]:
        lines += ["", "По рынкам (value-наблюдения):"]
        for name, m in sorted(rep["by_market"].items(), key=lambda kv: -kv[1]["n"]):
            roi = f" · ROI {pct(m['roi'])}" if m["roi"] is not None else ""
            wr = f" · заход {pct(m['winrate'])}" if m["winrate"] is not None else ""
            lines.append(f"  {name}: {m['n']} ({m['w']}–{m['l']}, возврат {m['void']}) · "
                         f"ср. EV {pct(m['avg_ev'])}{wr}{roi}")
    if rep.get("period_teams"):
        lines += ["", f"Периодные ИТБ (extra_lines, все матчи NHL; значимо при "
                      f"n≥{PERIOD_TEAM_MIN_N}):"]
        f3 = lambda x: "—" if x is None else f"{x:.3f}"
        for c in rep["period_teams"]:
            if c["n"] < PERIOD_TEAM_MIN_N:
                lines.append(f"  {c['label']}: недостаточно данных (N={c['n']})")
            else:
                lines.append(f"  {c['label']}: модель {f3(c['model'])}, "
                             f"рынок {f3(c['market'])}, факт {f3(c['fact'])} "
                             f"· {c['decided']} матчей.")
    lines += ["", "Это бэктест без реальных ставок: честная линия Pinnacle на момент "
              "снимка против цены Пари, исход — по фактическому счёту."]
    return "\n".join(lines)
