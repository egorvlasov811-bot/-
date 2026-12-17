"""Справка «ИТБ обеих команд»: модельные вероятности ИТБ + цены Пари/Фонбет,
EV, краткие фичи модели и периодные ИТБ из extra_lines. Только чтение БД,
0 запросов к API. Отображение/справка, не сигнал к ставке и не автоставка.

Ключи рынков в БД: основные ИТБ — nhl_picks/nhl_lines market='team',
side='home_over'/'away_over' (market='totals' — общий тотал матча, не ИТБ);
периодные — extra_lines market='team_totals_p1/p2', side='team1_over'/…
(game_id там — хэш события Odds API, поэтому стыкуем по именам команд).
EV = p_model * price - 1 (сырая модельная p, без де-байаса — справка).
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


def _main_lines(db, snap: dict) -> tuple:
    """(линии, taken_at снимка линий). Последний снимок с рынком team:
    лёгкие/динамические снимки его не пишут. Модельная p — из nhl_picks,
    где её нет — честная линия Shin с пометкой «(рынок)», без бейджа модели."""
    row = db.execute("SELECT MAX(snapshot_id) FROM nhl_lines WHERE game_id=? "
                     "AND market='team'", (snap["game_id"],)).fetchone()
    sid = row[0] if row else None
    if sid is None:
        return [], None
    ts = db.execute("SELECT taken_at FROM nhl_snapshots WHERE id=?",
                    (sid,)).fetchone()
    rows = db.execute(
        "SELECT l.side, l.point, l.ru, l.best, l.fair, p.model, p.price "
        "FROM nhl_lines l LEFT JOIN nhl_picks p ON p.snapshot_id = l.snapshot_id "
        "AND p.game_id = l.game_id AND p.market = l.market AND p.side = l.side "
        "AND p.point = l.point WHERE l.snapshot_id = ? AND l.market = 'team' "
        "AND l.side IN ('home_over','away_over')", (sid,)).fetchall()
    out = []
    for r in rows:
        model = r["model"] is not None
        p = r["model"] if model else r["fair"]
        if p is None:
            continue
        price = r["ru"] or r["best"] or r["price"]
        ev = p * price - 1 if price else None
        out.append({"team": snap["home"] if r["side"] == "home_over" else snap["away"],
                    "side": r["side"], "point": float(r["point"]), "prob": p,
                    "price": price, "ev": ev,
                    "badge": _badge(p, ev) if model else "",
                    "model": model, "period": 0})
    out.sort(key=lambda x: (x["ev"] is None, -(x["ev"] or 0)))
    return out, (ts["taken_at"] if ts else None)


def _period_lines(db, snap: dict, now: datetime) -> List[dict]:
    from . import rolling_form
    try:
        rows = db.execute(
            "SELECT * FROM extra_lines WHERE sport='hockey' AND home=? AND away=? "
            "AND market IN ('team_totals_p1','team_totals_p2') "
            "AND side IN ('team1_over','team2_over') AND taken_at <= ? "
            "ORDER BY taken_at DESC", (snap["home"], snap["away"],
                                      now.isoformat())).fetchall()
    except sqlite3.OperationalError:
        return []
    seen, out = set(), []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        leg = dict(r)
        try:
            est = rolling_form.leg_estimate(db, leg, snap["home"], snap["away"])
        except Exception:
            est = None
        p = est["adj"] if est and est.get("adj") is not None else r["fair"]
        if p is None:
            continue
        price = r["ru"]
        ev = p * price - 1 if price else None
        parsed = rolling_form._parse_leg(leg, snap["home"], snap["away"])
        period = int(r["market"][-1])
        team = parsed[2] if parsed else (snap["home"] if r["side"] == "team1_over"
                                         else snap["away"])
        out.append({"team": team, "side": r["side"], "point": float(r["point"]),
                    "prob": p, "price": price, "ev": ev,
                    "badge": _badge(p, ev), "period": period,
                    "model": est is not None and est.get("adj") is not None})
    out.sort(key=lambda x: (x["period"], x["ev"] is None, -(x["ev"] or 0)))
    return out


def collect(db, sport: str = "nhl", now: Optional[datetime] = None,
            value_only: bool = False) -> List[dict]:
    now = now or datetime.now(timezone.utc)
    if sport.lower() != "nhl":
        return []
    out = []
    for snap in pp._latest_games(db, "nhl_snapshots", now):
        lines, lines_ts = _main_lines(db, snap)
        period = _period_lines(db, snap, now)
        if value_only:
            lines = [l for l in lines if l["badge"] == "value"]
            period = [l for l in period if l["badge"] == "value"]
            if not lines and not period:
                continue
        out.append({"game_id": snap["game_id"], "home": snap["home"],
                    "away": snap["away"], "start": snap["start"],
                    "taken_at": snap["taken_at"], "lines_taken_at": lines_ts,
                    "features": pp._features(db, "nhl", "nhl_snapshots", snap, now),
                    "lines": lines, "period": period})
    return out


BADGE_RU = {"value": "💎", "over": "⚠️", "prob": "◽", "": ""}


def _line_text(l: dict) -> str:
    if l["period"]:
        head = f"{l['period']}-й период ИТБ {l['point']:g}"
        if not l.get("model"):
            head += " (рынок)"
        head += " ·"
    else:
        head = f"ИТБ {l['point']:g} · основное время"
        if not l.get("model", True):
            head += " (рынок)"
    if l["price"] is None:
        return f"{head} {l['prob'] * 100:.1f}% · цена не установлена"
    ev = f"EV {l['ev'] * 100:+.1f}%" if l["ev"] is not None else "EV —"
    return (f"{head} {l['prob'] * 100:.1f}% · кэф {l['price']:.2f} · {ev} "
            f"{BADGE_RU[l['badge']]}").strip()


def render(matches: List[dict]) -> str:
    if not matches:
        return "📋 ИТБ обеих команд: будущих матчей NHL в снимках нет."
    lines = ["📋 ИТБ обеих команд (справка, не сигнал):"]
    for m in matches:
        ko = pp._dt(m["start"]).astimezone(pp.MSK).strftime("%d.%m %H:%M")
        lines.append(f"\n🏒 {m['home']} — {m['away']}, {ko} МСК")
        f = m["features"]
        stars = [i for i in (f["injuries"]["home"] + f["injuries"]["away"])
                 if i["star"] and i["status"] in ("out", "ir")]
        lines.append("🏥 Травмы звёзд: " + (", ".join(
            f"{i['player']} ({i['status']})" for i in stars) or "—"))
        lines.append(f"🥅 Вратари: {pp._f_line(f, 'goalies')}")
        lines.append(f"📈 GSAx: {pp._f_line(f, 'gsax')}")
        lines.append(f"🔄 B2B: {pp._f_line(f, 'b2b')}")
        lines.append(f"📊 PDO: {pp._f_line(f, 'pdo')}")
        if m.get("lines_taken_at") and m["lines_taken_at"] != m["taken_at"]:
            lt = pp._dt(m["lines_taken_at"]).astimezone(pp.MSK).strftime("%d.%m %H:%M")
            lines.append(f"  (линии ИТБ из снимка {lt} МСК — последний с рынком team)")
        for team in (m["home"], m["away"]):
            tl = [l for l in m["lines"] if l["team"] == team]
            if not tl:
                continue
            lines.append(f"  {team}:")
            lines += ["    " + _line_text(l) for l in tl]
        if m["period"]:
            lines.append("  📊 Периодные ИТБ:")
            lines += ["    " + _line_text(l) for l in m["period"]]
        else:
            lines.append("  📊 Периодные ИТБ: нет данных (extra_lines пуст)")
    lines.append("\nСправка: EV по сырой модельной p; 💎 EV≥+1%, ⚠️ p≥80% и EV<0, "
                 "◽ только вероятная. Не автоставка.")
    return "\n".join(lines)
