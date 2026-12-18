"""Справка «Периодные рынки (тотал/ИТБ/фора)» NHL/NBA/футбол: три блока —
📊 тотал периода, 🎯 ИТБ команд (основное время + периодные), ⚖️ фора
периода. Модельные вероятности ИТБ + цены Пари/Фонбет, EV, краткие фичи
модели; периодные тоталы/форы — честная линия Shin из extra_lines («рынок»).
Только чтение БД, 0 запросов к API. Справка, не сигнал к ставке и не автоставка.

Ключи рынков в БД: основные ИТБ — nhl_lines/nba_lines market='team'
(NHL side='home_over'/'away_over', NBA side='<команда>_over');
периодные — extra_lines market='team_totals_p1/p2'/'totals_p1'/'spreads_p1'
(NHL) и 'totals_h1'/'spreads_h1' (NBA); game_id там — хэш события Odds API,
поэтому стыкуем по именам команд. team_totals_h1 Pinnacle не отдаёт —
«нет данных». EV = p * price - 1 (сырая p, без де-байаса — справка).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import List, Optional

from . import preliminary_picks as pp

MIN_EV = 0.01        # 💎 валуй
OVER_P = 0.80        # ⚠️ переоценка: p >= 80% и EV < 0
PROB_LOW = 0.68      # серый «только вероятная»: 68% <= p < 80% и EV < +1%


def _badge(p: float, ev: Optional[float]) -> str:
    if ev is not None and ev >= MIN_EV:
        return "value"
    if ev is not None and p >= OVER_P and ev < 0:
        return "over"
    if PROB_LOW <= p < OVER_P and (ev is None or ev < MIN_EV):
        return "prob"
    return ""


def _main_lines(db, snap: dict, sport: str = "nhl") -> tuple:
    """(линии, taken_at снимка линий). Последний снимок с рынком team:
    лёгкие/динамические снимки его не пишут. Модельная p — из picks журнала,
    где её нет — честная линия Shin с пометкой «(рынок)», без бейджа модели.
    NHL side='home_over'/'away_over'; NBA side='<команда>_over'.
    Футбол: таблица snapshots не хранит линий по рынкам — основной блок пуст."""
    if sport == "football":
        return [], None
    s_t, l_t, p_t = pp.SPORTS[sport]
    row = db.execute(f"SELECT MAX(snapshot_id) FROM {l_t} WHERE game_id=? "
                     "AND market='team'", (snap["game_id"],)).fetchone()
    sid = row[0] if row else None
    if sid is None:
        return [], None
    ts = db.execute(f"SELECT taken_at FROM {s_t} WHERE id=?", (sid,)).fetchone()
    rows = db.execute(
        f"SELECT l.side, l.point, l.ru, l.best, l.fair, p.model, p.price "
        f"FROM {l_t} l LEFT JOIN {p_t} p ON p.snapshot_id = l.snapshot_id "
        f"AND p.game_id = l.game_id AND p.market = l.market AND p.side = l.side "
        f"AND p.point = l.point WHERE l.snapshot_id = ? AND l.market = 'team' "
        f"AND l.side LIKE '%\\_over' ESCAPE '\\'", (sid,)).fetchall()
    out = []
    for r in rows:
        if sport == "nhl":
            team = snap["home"] if r["side"] == "home_over" else snap["away"]
        else:
            team = next((t for t in (snap["home"], snap["away"])
                         if r["side"] == f"{t}_over"), None)
            if team is None:
                continue
        model = r["model"] is not None
        p = r["model"] if model else r["fair"]
        if p is None:
            continue
        price = r["ru"] or r["best"] or r["price"]
        ev = p * price - 1 if price else None
        out.append({"team": team, "side": r["side"], "point": float(r["point"]),
                    "prob": p, "price": price, "ev": ev,
                    "badge": _badge(p, ev) if model else "",
                    "model": model, "period": 0})
    out.sort(key=lambda x: (x["ev"] is None, -(x["ev"] or 0)))
    return out, (ts["taken_at"] if ts else None)


SP_KEY = {"nhl": "hockey", "nba": "basketball", "football": "football"}


def _period_lines(db, snap: dict, now: datetime, sport: str = "nhl") -> List[dict]:
    """Периодные ИТБ команд из extra_lines. NHL: rolling-оценка модели,
    где её нет — Shin («рынок»); NBA/футбол: только Shin (rolling-слоя нет)."""
    from . import extra_markets as em, rolling_form
    sp_key = SP_KEY[sport]
    markets = ("team_totals_p1", "team_totals_p2") if sport == "nhl" \
        else ("team_totals_h1",)
    ph = ",".join("?" * len(markets))
    try:
        rows = db.execute(
            f"SELECT * FROM extra_lines WHERE sport=? AND home=? AND away=? "
            f"AND market IN ({ph}) "
            "AND side IN ('team1_over','team2_over') AND taken_at <= ? "
            "ORDER BY taken_at DESC", (sp_key, snap["home"], snap["away"],
                                      *markets, now.isoformat())).fetchall()
    except sqlite3.OperationalError:
        return []
    seen, out = set(), []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        leg = dict(r)
        est = None
        if sport == "nhl":
            try:
                est = rolling_form.leg_estimate(db, leg, snap["home"], snap["away"])
            except Exception:
                est = None
        p = est["adj"] if est and est.get("adj") is not None else r["fair"]
        if p is None:
            continue
        price = r["ru"]
        ev = p * price - 1 if price else None
        model = est is not None and est.get("adj") is not None
        out.append({"team": snap["home"] if r["side"] == "team1_over" else snap["away"],
                    "side": r["side"], "point": float(r["point"]),
                    "prob": p, "price": price, "ev": ev,
                    "badge": _badge(p, ev) if model else "",
                    "period": em._period_key(r["market"]), "kind": "itb",
                    "label": em._label(r["market"], r["side"], r["point"],
                                       snap["home"], snap["away"], sport),
                    "model": model})
    out.sort(key=lambda x: (str(x["period"]), x["ev"] is None, -(x["ev"] or 0)))
    return out


def _period_market_lines(db, snap: dict, now: datetime, sport: str,
                         kind: str) -> List[dict]:
    """Тоталы/форы периодов из extra_lines: честная линия Shin («рынок»),
    без модельного бейджа. kind: 'total' | 'spread'."""
    from . import extra_markets as em
    sp_key = SP_KEY[sport]
    markets = (("totals_p1", "totals_p2", "totals_h1", "totals_q1")
               if kind == "total" else
               ("spreads_p1", "spreads_p2", "spreads_h1", "spreads_q1"))
    ph = ",".join("?" * len(markets))
    try:
        rows = db.execute(
            f"SELECT * FROM extra_lines WHERE sport=? AND home=? AND away=? "
            f"AND market IN ({ph}) AND taken_at <= ? ORDER BY taken_at DESC",
            (sp_key, snap["home"], snap["away"], *markets,
             now.isoformat())).fetchall()
    except sqlite3.OperationalError:
        return []
    seen, out = set(), []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        p = r["fair"]
        if p is None:
            continue
        price = r["ru"]
        ev = p * price - 1 if price else None
        out.append({"side": r["side"], "point": float(r["point"]),
                    "prob": p, "price": price, "ev": ev, "badge": "",
                    "period": em._period_key(r["market"]), "kind": kind,
                    "label": em._label(r["market"], r["side"], r["point"],
                                       snap["home"], snap["away"], sport),
                    "model": False})
    out.sort(key=lambda x: (str(x["period"]), x["ev"] is None, -(x["ev"] or 0)))
    return out


def collect(db, sport: str = "nhl", now: Optional[datetime] = None,
            value_only: bool = False) -> List[dict]:
    """sport: nhl | nba | football | all. value_only оставляет только модельные
    💎-линии (рыночные тоталы/форы периодов — справка без модельного бейджа)."""
    now = now or datetime.now(timezone.utc)
    sports = [s.lower() for s in ("nhl", "nba", "football")] \
        if sport.lower() == "all" else [sport.lower()]
    out = []
    for sp in sports:
        if sp not in SP_KEY:
            continue
        s_t = "snapshots" if sp == "football" else pp.SPORTS[sp][0]
        snaps = pp._football_games(db, now) if sp == "football" \
            else pp._latest_games(db, s_t, now)
        for snap in snaps:
            lines, lines_ts = _main_lines(db, snap, sp)
            period = _period_lines(db, snap, now, sp)
            totals = _period_market_lines(db, snap, now, sp, "total")
            spreads = _period_market_lines(db, snap, now, sp, "spread")
            if value_only:
                lines = [l for l in lines if l["badge"] == "value"]
                period = [l for l in period if l["badge"] == "value"]
                totals, spreads = [], []
                if not lines and not period:
                    continue
            out.append({"sport": sp, "game_id": snap["game_id"],
                        "home": snap["home"], "away": snap["away"],
                        "start": snap["start"],
                        "taken_at": snap["taken_at"], "lines_taken_at": lines_ts,
                        "features": pp._features(db, sp, s_t, snap, now),
                        "lines": lines, "period": period,
                        "period_totals": totals, "period_spreads": spreads})
    return out


BADGE_RU = {"value": "💎", "over": "⚠️", "prob": "◽", "": ""}


def _line_text(l: dict) -> str:
    if l.get("label"):
        head = l["label"] + ("" if l.get("model") else " (рынок)") + " ·"
    else:
        head = f"ИТБ {l['point']:g} · основное время"
        if not l.get("model", True):
            head += " (рынок)"
    if l["price"] is None:
        return f"{head} {l['prob'] * 100:.1f}% · цена не установлена"
    ev = f"EV {l['ev'] * 100:+.1f}%" if l["ev"] is not None else "EV —"
    return (f"{head} {l['prob'] * 100:.1f}% · кэф {l['price']:.2f} · {ev} "
            f"{BADGE_RU[l['badge']]}").strip()


def _block(lines: List[dict], title: str, empty: str) -> List[str]:
    if not lines:
        return [f"  {title}: {empty}"]
    return [f"  {title}:"] + ["    " + _line_text(l) for l in lines]


def render(matches: List[dict]) -> str:
    if not matches:
        return "📋 Периодные рынки: будущих матчей NHL/NBA/футбола в снимках нет."
    lines = ["📋 Периодные рынки (тотал/ИТБ/фора) — справка, не сигнал:"]
    for m in matches:
        ko = pp._dt(m["start"]).astimezone(pp.MSK).strftime("%d.%m %H:%M")
        icon = {"nhl": "🏒", "nba": "🏀", "football": "⚽"}.get(m.get("sport", "nhl"), "🏒")
        lines.append(f"\n{icon} {m['home']} — {m['away']}, {ko} МСК")
        f = m["features"]
        if m.get("sport", "nhl") == "nhl":
            stars = [i for i in (f["injuries"]["home"] + f["injuries"]["away"])
                     if i["star"] and i["status"] in ("out", "ir")]
            lines.append("🏥 Травмы звёзд: " + (", ".join(
                f"{i['player']} ({i['status']})" for i in stars) or "—"))
            lines.append(f"🥅 Вратари: {pp._f_line(f, 'goalies')}")
            lines.append(f"📈 GSAx: {pp._f_line(f, 'gsax')}")
            lines.append(f"📊 PDO: {pp._f_line(f, 'pdo')}")
        lines.append(f"🔄 B2B: {pp._f_line(f, 'b2b')}")
        if m.get("lines_taken_at") and m["lines_taken_at"] != m["taken_at"]:
            lt = pp._dt(m["lines_taken_at"]).astimezone(pp.MSK).strftime("%d.%m %H:%M")
            lines.append(f"  (линии ИТБ из снимка {lt} МСК — последний с рынком team)")
        lines += _block(m.get("period_totals", []), "📊 Тотал периода",
                        "нет данных (extra_lines пуст)")
        lines.append("  🎯 ИТБ команд:")
        itb = []
        for team in (m["home"], m["away"]):
            tl = [l for l in m["lines"] if l["team"] == team]
            if not tl:
                continue
            itb.append(f"    {team}:")
            itb += ["      " + _line_text(l) for l in tl]
        itb += ["    " + _line_text(l) for l in m["period"]]
        lines += itb or ["    нет данных"]
        lines += _block(m.get("period_spreads", []), "⚖️ Фора периода",
                        "нет данных (extra_lines пуст)")
    lines.append("\nСправка: EV по сырой p (модель или рынок Shin); 💎 EV≥+1%, "
                 "⚠️ p≥80% и EV<0, ◽ только вероятная — бейджи только на "
                 "модельных линиях. Не автоставка.")
    return "\n".join(lines)
