"""Журнал NHL: прогнозы, ставки бота, итоги и CLV — как футбольный journal.

Снимок пишется при каждом разборе матча с линией (бот, `nhl-journal run
--snapshot`) — из уже скачанных кэфов, без лишних кредитов:
  * модель и честная линия по победе с ОТ;
  * честная вероятность каждого рынка (победа, тоталы, фора ±1.5) —
    по ней потом считается CLV;
  * ставки, которые бот рекомендовал (✅), с ценой и уверенностью.

Итоги — бесплатно из API NHL. Закрывающая линия — последний снимок не раньше
чем за CLOSE_HOURS до вбрасывания и позже снимка ставки; CSV с закрытием,
как в футболе, для NHL нет. Поэтому CLV есть только у матчей, которые
разбирали ещё раз перед игрой (вручную или таймером).
"""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

CLOSE_HOURS = 3.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS nhl_snapshots (
  id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER, home TEXT, away TEXT,
  start TEXT, m_home REAL, f_home REAL, m_over55 REAL,
  g_home TEXT, g_away TEXT, g_confirmed INTEGER
);
CREATE TABLE IF NOT EXISTS nhl_lines (
  snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT, point TEXT,
  fair REAL, best REAL
);
CREATE TABLE IF NOT EXISTS nhl_picks (
  snapshot_id INTEGER, game_id INTEGER, label TEXT, market TEXT, side TEXT,
  point TEXT, price REAL, prob REAL, model REAL, ev REAL, confidence TEXT
);
CREATE TABLE IF NOT EXISTS nhl_results (
  game_id INTEGER PRIMARY KEY, hg INTEGER, ag INTEGER, last_period TEXT
);
"""


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    from . import journal
    db = journal.connect(path or journal.DEFAULT_DB)
    db.executescript(SCHEMA)
    return db


def _key(b) -> tuple:
    k = tuple(b.key) + ("",) * (3 - len(b.key))
    return k[0], k[1], str(k[2])


def record(db: sqlite3.Connection, v, now: Optional[datetime] = None) -> Optional[int]:
    """Снимок разбора (HView). Без линии не пишется — сравнивать не с чем."""
    if not v.line.get("ml") and not v.bets:
        return None
    now = now or datetime.now(timezone.utc)
    g, m = v.game, v.model
    ml = v.line.get("ml") or {}
    gh, ga = v.goalies or (None, None)
    conf = int(bool(gh and ga and gh.confirmed and ga.confirmed))
    cur = db.execute(
        "INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start, m_home, "
        "f_home, m_over55, g_home, g_away, g_confirmed) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (now.isoformat(), g.id, g.home, g.away, g.start, m["ml_home"], ml.get("home"),
         m.get("over_5.5"), gh.name if gh else None, ga.name if ga else None, conf))
    sid = cur.lastrowid
    for b in v.bets:
        db.execute("INSERT INTO nhl_lines VALUES (?,?,?,?,?,?,?)",
                   (sid, g.id, *_key(b), b.prob, b.best))
    for b, c in v.picks:
        db.execute("INSERT INTO nhl_picks VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (sid, g.id, b.label, *_key(b), b.best, b.prob, b.model, b.ev, c))
    db.commit()
    return sid


# ------------------------------------------------------------------ итоги
def update_results(db: sqlite3.Connection, data, now: Optional[datetime] = None) -> int:
    """Счёт сыгранных матчей журнала из API NHL (data — NhlData)."""
    now = now or datetime.now(timezone.utc)
    rows = db.execute(
        "SELECT game_id, MIN(start) AS start FROM nhl_snapshots WHERE game_id NOT IN "
        "(SELECT game_id FROM nhl_results) GROUP BY game_id").fetchall()
    days = set()
    for r in rows:
        st = _parse(r["start"])
        if st < now - timedelta(hours=4):
            days.add((st - timedelta(hours=6)).date())
    done = 0
    for d in sorted(days):
        try:
            games = data.day(d)
        except Exception as e:
            print(f"NHL {d}: результаты недоступны ({e})")
            continue
        want = {r["game_id"] for r in rows}
        for g in games:
            if g.id in want and g.finished:
                db.execute("INSERT OR REPLACE INTO nhl_results VALUES (?,?,?,?)",
                           (g.id, g.hg, g.ag, g.last_period))
                done += 1
        db.commit()
    db.commit()
    return done


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def settle(market: str, side: str, point: str, hg: int, ag: int) -> Optional[bool]:
    """Исход ставки по итоговому счёту (ОТ и буллитный гол включены — как у контор)."""
    if market == "ml":
        return hg > ag if side == "home" else ag > hg
    if market == "totals":
        line = float(point)
        return (hg + ag > line) if side == "over" else (hg + ag < line)
    if market == "spreads":
        diff = (hg - ag) if side == "home" else (ag - hg)
        return diff + float(point) > 0
    return None


def _closing(db, game_id: int, start: str, after: str, key: tuple) -> Optional[float]:
    lo = (_parse(start) - timedelta(hours=CLOSE_HOURS)).isoformat()
    row = db.execute(
        "SELECT l.fair FROM nhl_lines l JOIN nhl_snapshots s ON s.id = l.snapshot_id "
        "WHERE l.game_id=? AND l.market=? AND l.side=? AND l.point=? AND s.taken_at > ? "
        "AND s.taken_at >= ? AND s.taken_at < ? ORDER BY s.taken_at DESC LIMIT 1",
        (game_id, *key, after, lo, _parse(start).isoformat())).fetchone()
    return row["fair"] if row else None


# ------------------------------------------------------------------ отчёт
def report(db: sqlite3.Connection) -> dict:
    """Log-loss победы с ОТ (первый снимок по матчу) и итоги ставок бота.

    Ставка по матчу учитывается один раз — первая рекомендация (как в журнале
    футбола: прогноз, доступный заранее)."""
    rows = db.execute(
        "SELECT s.*, r.hg, r.ag FROM nhl_snapshots s JOIN nhl_results r USING (game_id) "
        "WHERE s.id = (SELECT MIN(id) FROM nhl_snapshots s2 WHERE s2.game_id = s.game_id)"
    ).fetchall()
    ll: Dict[str, list] = {"model": [], "line": []}
    for r in rows:
        y = r["hg"] > r["ag"]
        for k, col in (("model", "m_home"), ("line", "f_home")):
            p = r[col]
            if p is not None:
                p = min(max(p, 1e-6), 1 - 1e-6)
                ll[k].append(-math.log(p if y else 1 - p))
    picks = db.execute(
        "SELECT p.*, s.taken_at, s.start, r.hg, r.ag FROM nhl_picks p "
        "JOIN nhl_snapshots s ON s.id = p.snapshot_id JOIN nhl_results r USING (game_id) "
        "WHERE p.snapshot_id = (SELECT MIN(p2.snapshot_id) FROM nhl_picks p2 "
        "WHERE p2.game_id = p.game_id AND p2.market = p.market AND p2.side = p.side "
        "AND p2.point = p.point)").fetchall()
    pnl, clv, by_conf = [], [], {}
    for p in picks:
        won = settle(p["market"], p["side"], p["point"], p["hg"], p["ag"])
        if won is None or not p["price"]:
            continue
        r = p["price"] - 1 if won else -1.0
        pnl.append(r)
        c = "средняя" if (p["confidence"] or "").startswith("средняя") else "низкая"
        by_conf.setdefault(c, []).append(r)
        cf = _closing(db, p["game_id"], p["start"], p["taken_at"],
                      (p["market"], p["side"], p["point"]))
        if cf:
            clv.append(p["price"] * cf - 1)

    def avg(xs):
        return sum(xs) / len(xs) if xs else None
    return {
        "matches": len(rows),
        "logloss": {k: avg(v) for k, v in ll.items()},
        "logloss_n": {k: len(v) for k, v in ll.items()},
        "picks": len(pnl), "roi": avg(pnl),
        "by_conf": {k: (len(v), avg(v)) for k, v in by_conf.items()},
        "clv_n": len(clv), "clv_mean": avg(clv),
        "clv_beat": (sum(1 for c in clv if c > 0) / len(clv)) if clv else None,
        "snapshots": db.execute("SELECT COUNT(*) FROM nhl_snapshots").fetchone()[0],
        "picks_total": db.execute("SELECT COUNT(*) FROM nhl_picks").fetchone()[0],
    }


def render_report(rep: dict) -> str:
    f = lambda x: "—" if x is None else f"{x:.4f}"
    pc = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    lines = ["ЖУРНАЛ NHL",
             f"Снимков: {rep['snapshots']}, сыгранных матчей: {rep['matches']}"]
    if rep["matches"]:
        ll, n = rep["logloss"], rep["logloss_n"]
        lines += ["", "Победа с ОТ (log-loss, меньше — лучше):",
                  f"  модель            {f(ll['model'])}  [{n['model']}]",
                  f"  линия на снимке   {f(ll['line'])}  [{n['line']}]"]
    lines += ["", f"Ставки бота (✅): записано {rep['picks_total']}, сыграно {rep['picks']}, "
                  f"ROI {pc(rep['roi'])}"]
    for c, (k, r) in sorted(rep["by_conf"].items()):
        lines.append(f"  уверенность {c}: {k} ставок, ROI {pc(r)}")
    if rep["clv_n"]:
        lines.append(f"CLV: {rep['clv_mean'] * 100:+.2f}% в среднем, лучше закрытия в "
                     f"{rep['clv_beat'] * 100:.0f}% случаев ({rep['clv_n']} ставок)")
    else:
        lines.append(f"CLV пока не посчитан: нужен повторный снимок за ≤{CLOSE_HOURS:g} ч "
                     "до игры (разбор в боте или `nhl-journal run --snapshot`).")
    return "\n".join(lines)


def snapshot_all(service, db: sqlite3.Connection, hours: float = 30.0,
                 now: Optional[datetime] = None) -> int:
    """Снимок всех матчей в ближайшие hours часов: один запрос линии (3 кредита)."""
    now = now or datetime.now(timezone.utc)
    n = 0
    for g in service.upcoming(days=2):
        st = _parse(g.start)
        if not now < st <= now + timedelta(hours=hours):
            continue
        try:
            if record(db, service.analyze(g), now):
                n += 1
        except Exception as e:
            print(f"NHL {g.home} — {g.away}: {e}")
    return n
