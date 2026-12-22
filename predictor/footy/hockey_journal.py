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
from datetime import date, datetime, timedelta, timezone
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
  point TEXT, price REAL, prob REAL, model REAL, ev REAL, confidence TEXT,
  advice_top INTEGER DEFAULT 0   -- 1 = топ-2 совета бота; остальные — аналитика
);
CREATE TABLE IF NOT EXISTS nhl_results (
  game_id INTEGER PRIMARY KEY, hg INTEGER, ag INTEGER, last_period TEXT,
  p1 INTEGER, p2 INTEGER, p3 INTEGER,   -- голы по периодам (для ТБ 0.5 периодов)
  hp1 INTEGER, ap1 INTEGER, hp2 INTEGER, ap2 INTEGER, hp3 INTEGER, ap3 INTEGER
);
-- КХЛ: каркас на будущее (The Odds API пока не покрывает КХЛ — снимки пустые;
-- линия Пари/Фонбета есть, коды исходов те же, что у НХЛ). Итогов нет:
-- бесплатного источника счёта КХЛ в проекте нет — КХЛ не автоставится.
CREATE TABLE IF NOT EXISTS khl_snapshots (
  id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER, home TEXT, away TEXT,
  start TEXT, m_home REAL, f_home REAL, m_over55 REAL,
  g_home TEXT, g_away TEXT, g_confirmed INTEGER
);
CREATE TABLE IF NOT EXISTS khl_lines (
  snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT, point TEXT,
  fair REAL, best REAL, ru REAL
);
"""


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    from . import journal
    db = journal.connect(path or journal.DEFAULT_DB)
    db.executescript(SCHEMA)
    cols = {r[1] for r in db.execute("PRAGMA table_info(nhl_lines)")}
    if "ru" not in cols:     # кэф Пари/Фонбета на момент снимка (добавлено позже)
        db.execute("ALTER TABLE nhl_lines ADD COLUMN ru REAL")
    cols = {r[1] for r in db.execute("PRAGMA table_info(nhl_results)")}
    for c in ("p1", "p2", "p3"):
        if c not in cols:    # голы по периодам (добавлено позже)
            db.execute(f"ALTER TABLE nhl_results ADD COLUMN {c} INTEGER")
    for c in ("hp1", "ap1", "hp2", "ap2", "hp3", "ap3"):
        if c not in cols:    # голы по командам и периодам (периодные ИТБ)
            db.execute(f"ALTER TABLE nhl_results ADD COLUMN {c} INTEGER")
    cols = {r[1] for r in db.execute("PRAGMA table_info(nhl_picks)")}
    if "advice_top" not in cols:   # все советы в picks; топ-2 бота помечены (19.12)
        db.execute("ALTER TABLE nhl_picks ADD COLUMN advice_top INTEGER DEFAULT 0")
        db.execute("UPDATE nhl_picks SET advice_top=1")   # старые строки были топ-2
    return db


def _key(b) -> tuple:
    k = tuple(b.key)
    if len(k) == 4:          # инд. тотал: ('team', home, over, 2.5)
        return k[0], f"{k[1]}_{k[2]}", str(k[3])
    k = k + ("",) * (3 - len(k))
    return k[0], k[1], str(k[2])


MARKETS = {"ml": "Победа с ОТ", "totals": "Тотал с ОТ", "spreads": "Фора ±1.5 с ОТ",
           "reg1x2": "1X2 осн. время", "regdc": "Двойной шанс осн.",
           "regtot": "Тотал осн. время", "regsp": "Фора осн. время",
           "team": "Инд. тотал осн.", "ptot": "ТБ 0.5 периода"}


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
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, fair, "
                   "best, ru) VALUES (?,?,?,?,?,?,?,?)",
                   (sid, g.id, *_key(b), b.prob, b.best, getattr(b, "ru", None)))
    top_map = {id(b): c for b, c in v.picks}
    for b in v.bets:          # все советы с confidence (19.12); топ-2 бота = advice_top 1
        c = getattr(b, "conf_label", None) or top_map.get(id(b))
        if not c:
            continue        # не совет (не прошёл фильтры repick)
        pr = getattr(b, "pick_price", None) or getattr(b, "ru", None) or b.best
        db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
                   "point, price, prob, model, ev, confidence, advice_top) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sid, g.id, b.label, *_key(b), pr, b.prob, b.model,
                    b.prob * pr - 1 if pr else None, c, int(id(b) in top_map)))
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
                pg = g.period_goals or (None, None, None)
                tp = g.team_period_goals or (None,) * 6
                db.execute("INSERT OR REPLACE INTO nhl_results VALUES "
                           "(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (g.id, g.hg, g.ag, g.last_period, *pg, *tp))
                done += 1
        db.commit()
    db.commit()
    return done


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def backfill_period_goals(db: sqlite3.Connection, data=None) -> int:
    """Бэкфилл голов по командам в периодах (hp1/ap1/…) для уже записанных
    итогов: бесплатные сводки NHL API по дням матчей (0 кредитов)."""
    from .data.nhl import NhlData
    data = data or NhlData()
    rows = db.execute(
        "SELECT r.game_id, s.start FROM nhl_results r "
        "JOIN (SELECT game_id, MAX(start) AS start FROM nhl_snapshots GROUP BY game_id) s "
        "ON s.game_id = r.game_id WHERE r.hp1 IS NULL").fetchall()
    by_day: dict = {}
    for r in rows:
        by_day.setdefault(r["start"][:10], {})[r["game_id"]] = True
    done = 0
    for day, ids in sorted(by_day.items()):
        try:
            games = data.day(date.fromisoformat(day))
        except Exception as e:
            print(f"backfill {day}: {e}")
            continue
        for g in games:
            if g.id in ids and g.team_period_goals:
                tp = g.team_period_goals
                db.execute("UPDATE nhl_results SET hp1=?, ap1=?, hp2=?, ap2=?, "
                           "hp3=?, ap3=? WHERE game_id=?", (*tp, g.id))
                done += 1
    db.commit()
    return done


def outcome(market: str, side: str, point: str, hg: int, ag: int,
            last_period: Optional[str], periods: Optional[tuple] = None,
            team_periods: Optional[tuple] = None) -> Optional[int]:
    """+1 выигрыш, 0 возврат, −1 проигрыш. Рынки «reg*»/«team» — по счёту
    основного времени (как у Пари), остальные — по итоговому (с ОТ).
    «ptot» — тотал периода: side «1_over»/«2_under», нужны голы по периодам.
    «team_totals_p1/p2/p3» — периодный ИТБ команды: side «team1_over»/…,
    нужны голы по командам и периодам (hp1, ap1, hp2, ap2, hp3, ap3)."""
    sgn = lambda x: (x > 0) - (x < 0)
    if market.startswith("team_totals_p"):
        if not team_periods or len(team_periods) < 6:
            return None
        p = int(market.rsplit("_", 1)[1][1:])
        team, ou = side.split("_", 1)
        goals = team_periods[(p - 1) * 2 + (0 if team == "team1" else 1)]
        if goals is None:
            return None
        return sgn(goals - float(point)) * (1 if ou == "over" else -1)
    if market.startswith("spreads_p"):
        if not team_periods or len(team_periods) < 6:
            return None
        p = int(market.rsplit("_", 1)[1][1:])
        h, a = team_periods[(p - 1) * 2], team_periods[(p - 1) * 2 + 1]
        if h is None or a is None:
            return None
        diff = h - a if side == "home" else a - h
        x = diff + float(point)
        return 1 if x > 0 else 0 if x == 0 else -1
    if market == "ptot":
        if "_" not in side:
            return None
        p, ou = side.split("_")
        x = _num(point)
        if not periods or len(periods) < 3 or periods[int(p) - 1] is None or x is None:
            return None
        return sgn(periods[int(p) - 1] - x) * (1 if ou == "over" else -1)
    if market.startswith("totals_p"):
        # тотал N-го периода (extra_lines): side over/under, нужны голы периода
        p = int(market.rsplit("_", 1)[1][1:])
        x = _num(point)
        if not periods or len(periods) < 3 or periods[p - 1] is None or x is None:
            return None
        return sgn(periods[p - 1] - x) * (1 if side == "over" else -1)
    if market in ("reg1x2", "regdc", "regtot", "regsp", "team"):
        if last_period in ("OT", "SO"):
            hg, ag = (hg - 1, ag) if hg > ag else (hg, ag - 1)
        if market == "reg1x2":
            d = sgn(hg - ag)
            v = {"home": 1, "draw": 0, "away": -1}.get(side)
            return None if v is None else (1 if v == d else -1)
        if market == "regdc":
            # real_bets хранит side в нижнем регистре ('x2'), советы — 'X2'
            ok = {"1X": hg >= ag, "X2": ag >= hg,
                  "12": hg != ag}.get((side or "").upper())
            return None if ok is None else (1 if ok else -1)
        x = _num(point)
        if x is None:
            return None
        if market == "regtot":
            return sgn(hg + ag - x) * (1 if side == "over" else -1)
        if market == "regsp":
            return sgn((hg - ag if side == "home" else ag - hg) + x)
        if "_" not in side:
            return None      # legacy team: ou лежал в point, линии нет
        team, ou = side.split("_")
        return sgn((hg if team == "home" else ag) - x) * (1 if ou == "over" else -1)
    return settle(market, side, point, hg, ag)


def _num(point) -> Optional[float]:
    """Числовая линия или None (пусто/мусор вроде 'over' в legacy-строках)."""
    try:
        return float(point)
    except (TypeError, ValueError):
        return None


def settle(market: str, side: str, point: str, hg: int, ag: int) -> Optional[int]:
    """+1 выигрыш, 0 возврат (линия точно в счёт), −1 проигрыш; None — не наш
    рынок. Итоговый счёт (ОТ и буллитный гол включены — как у контор)."""
    sgn = lambda x: (x > 0) - (x < 0)
    if market == "ml":
        return 1 if (hg > ag if side == "home" else ag > hg) else -1
    x = _num(point)
    if x is None:
        return None
    if market == "totals":
        return sgn(hg + ag - x) * (1 if side == "over" else -1)
    if market == "spreads":
        diff = (hg - ag) if side == "home" else (ag - hg)
        return sgn(diff + x)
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
        "SELECT p.*, s.taken_at, s.start, r.hg, r.ag, r.p1, r.p2, r.p3 FROM nhl_picks p "
        "JOIN nhl_snapshots s ON s.id = p.snapshot_id JOIN nhl_results r USING (game_id) "
        "WHERE p.snapshot_id = (SELECT MIN(p2.snapshot_id) FROM nhl_picks p2 "
        "WHERE p2.game_id = p.game_id AND p2.market = p.market AND p2.side = p.side "
        "AND p2.point = p.point) AND p.advice_top = 1").fetchall()
    pnl, clv, by_conf = [], [], {}
    for p in picks:
        if p["market"] == "ptot":
            o = outcome(p["market"], p["side"], p["point"], p["hg"], p["ag"],
                        None, (p["p1"], p["p2"], p["p3"]))
        else:
            o = settle(p["market"], p["side"], p["point"], p["hg"], p["ag"])
        if o is None or not p["price"]:
            continue
        r = p["price"] - 1 if o > 0 else 0.0 if o == 0 else -1.0
        pnl.append(r)
        cf0 = p["confidence"] or ""
        c = "средняя" if cf0.startswith("средняя") else "можно (маржа)" if \
            cf0.startswith("можно") else "низкая"
        by_conf.setdefault(c, []).append(r)
        cf = _closing(db, p["game_id"], p["start"], p["taken_at"],
                      (p["market"], p["side"], p["point"]))
        if cf:
            clv.append(p["price"] * cf - 1)

    def avg(xs):
        return sum(xs) / len(xs) if xs else None
    return {
        "markets": by_market(db),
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


def by_market(db: sqlite3.Connection, lo: float = 0.5, hi: float = 0.9) -> Dict[str, dict]:
    """Разрез по рынкам (первый снимок матча с кэфом конторы):
      * калибровка: средний честный шанс против доли выигрышей на линиях lo–hi;
      * тень Пари: ставка 1 ед. на каждый исход, где кэф Пари/Фонбета ≥ «брать от»
        (как у банка), — ROI и CLV против последнего снимка перед игрой."""
    from .value import min_price
    rows = db.execute(
        "SELECT l.*, s.taken_at, s.start, r.hg, r.ag, r.last_period, "
        "r.p1, r.p2, r.p3 FROM nhl_lines l "
        "JOIN nhl_snapshots s ON s.id = l.snapshot_id JOIN nhl_results r USING (game_id) "
        "WHERE l.snapshot_id = (SELECT MIN(s2.id) FROM nhl_snapshots s2 "
        "WHERE s2.game_id = l.game_id)").fetchall()
    out: Dict[str, dict] = {}
    for r in rows:
        p = r["fair"]
        if p is None or not lo <= p <= hi:
            continue
        o = outcome(r["market"], r["side"], r["point"], r["hg"], r["ag"],
                    r["last_period"], (r["p1"], r["p2"], r["p3"]))
        if o is None:
            continue
        m = out.setdefault(r["market"], {"n": 0, "p": 0.0, "w": 0.0, "bets": [], "clv": []})
        if o != 0:
            m["n"] += 1
            m["p"] += p
            m["w"] += 1 if o > 0 else 0
        ru = r["ru"]
        if ru and ru >= min_price(p):
            m["bets"].append(ru - 1 if o > 0 else 0.0 if o == 0 else -1.0)
            cf = _closing(db, r["game_id"], r["start"], r["taken_at"],
                          (r["market"], r["side"], r["point"]))
            if cf:
                m["clv"].append(ru * cf - 1)
    res = {}
    for k, m in out.items():
        b, c = m["bets"], m["clv"]
        res[k] = {"n": m["n"], "pred": m["p"] / m["n"] if m["n"] else None,
                  "hit": m["w"] / m["n"] if m["n"] else None,
                  "bets": len(b), "roi": sum(b) / len(b) if b else None,
                  "clv": sum(c) / len(c) if c else None, "clv_n": len(c)}
    return res


def render_markets(ms: Dict[str, dict]) -> List[str]:
    if not ms:
        return []
    pc = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    out = ["", "По рынкам (линии с шансом 50–90%):",
           "  рынок                 линий  шанс→факт   ставок Пари  ROI     CLV"]
    for k in MARKETS:
        m = ms.get(k)
        if not m:
            continue
        ph = (f"{m['pred'] * 100:.0f}→{m['hit'] * 100:.0f}%" if m["n"] else "—")
        out.append(f"  {MARKETS[k]:<21} {m['n']:>5}  {ph:<10} {m['bets']:>6}       "
                   f"{pc(m['roi']):<7} {pc(m['clv'])}")
    return out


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
    lines += render_markets(rep.get("markets") or {})
    return "\n".join(lines)


def snapshot_all(service, db: sqlite3.Connection, hours: float = 30.0,
                 now: Optional[datetime] = None) -> int:
    """Снимок всех матчей в ближайшие hours часов: один запрос линии (3 кредита)."""
    now = now or datetime.now(timezone.utc)
    n = 0
    entries = []
    for g in service.upcoming(days=2):
        st = _parse(g.start)
        if not now < st <= now + timedelta(hours=hours):
            continue
        try:
            v = service.analyze(g)
            try:   # shadow-советы (stake=0) для утренней аналитики; сбой не ломает снимок
                from . import real_bets as rb
                rb.record_shadow(db, v, "nhl", now)
                rb.record_shadow_extra(db, v, "nhl", now)
            except Exception as e:
                print(f"NHL shadow: {e}")
            if record(db, v, now):
                n += 1
                gh, ga = v.goalies or (None, None)
                entries.append({"home": g.home, "away": g.away, "start": g.start,
                                "game_id": g.id,
                                "g_home": gh.name if gh else None,
                                "g_away": ga.name if ga else None,
                                "confirmed": int(bool(gh and ga and
                                                      gh.confirmed and ga.confirmed))})
        except Exception as e:
            print(f"NHL {g.home} — {g.away}: {e}")
    if entries:
        # shadow-фичи: отображение, не расчёт, до валидации CLV; сбой не ломает снимок
        try:
            from . import team_form
            team_form.fill(db, entries, now=now)
        except Exception as e:
            print(f"nhl_team_form: {type(e).__name__}: {e}")
        try:   # официальный NHL: стартовые вратари за 2 ч до старта (бесплатно)
            from . import team_form
            team_form.update_goalie_status(db, entries, now=now)
        except Exception as e:
            print(f"goalie_status: {type(e).__name__}: {e}")
        try:   # us-БК: только фикс-снимок 21:00 МСК (+3 кредита), справка best_price
            from . import us_odds
            us_odds.collect(db, now=now)
        except Exception as e:
            print(f"us_odds: {type(e).__name__}: {e}")
        try:
            from . import injury_report
            injury_report.fill(db, entries, now=now)
        except Exception as e:
            print(f"injury_report: {type(e).__name__}: {e}")
    return n


def snapshot_khl(provider, db: sqlite3.Connection, hours: float = 36.0,
                 now: Optional[datetime] = None, rubooks=None) -> int:
    """Снимок КХЛ: линия The Odds API (icehockey_khl, Shin по Pinnacle) +
    цена Пари/Фонбета. Каркас: пока API не покрывает КХЛ — вежливый пропуск
    без кредитов; модели/вратарей у КХЛ нет (m_home NULL)."""
    import zlib
    now = now or datetime.now(timezone.utc)
    try:
        evs = provider.events("icehockey_khl", markets="h2h,totals,spreads")
    except Exception as e:
        print(f"КХЛ: The Odds API не отдал линию ({type(e).__name__}) — снимок пропущен")
        return 0
    if not evs:
        print("КХЛ: событий в The Odds API нет (покрытие не активно) — снимок пропущен")
        return 0
    from .data.rubk import RuBooks
    from . import us_ru
    from .value import remove_margin_shin
    rb = rubooks if rubooks is not None else RuBooks(books=["pari", "fonbet"])

    def ru_max(ru: dict, key: tuple):
        xs = [us_ru._price(o, key) for o in ru.values()]
        xs = [x for x in xs if x]
        return max(xs) if xs else None

    n = 0
    for e in evs:
        try:
            st = _parse(e.commence)
        except ValueError:
            continue
        if not now < st <= now + timedelta(hours=hours):
            continue
        pin = (getattr(e, "per_book", None) or {}).get("pinnacle") or {}
        ru = rb.us_prices("khl", e.home, e.away, e.commence)
        lines = []
        ml = pin.get("ml") or {}
        if ml.get("home") and ml.get("away"):
            p = remove_margin_shin({"home": ml["home"], "away": ml["away"]})
            for side in ("home", "away"):
                lines.append(("ml", side, "", p[side],
                              (e.odds.get("ml") or {}).get(side), ru_max(ru, ("ml", side))))
        for ln, sd in (pin.get("totals") or {}).items():
            if not (sd.get("over") and sd.get("under")):
                continue
            p = remove_margin_shin({"over": sd["over"], "under": sd["under"]})
            for side in ("over", "under"):
                lines.append(("totals", side, ln, p[side],
                              ((e.odds.get("totals") or {}).get(ln) or {}).get(side),
                              ru_max(ru, ("totals", side, ln))))
        sp = pin.get("spreads") or {}
        for side, pts in sp.items():
            other = "away" if side == "home" else "home"
            for pt, price in pts.items():
                opp = (sp.get(other) or {}).get(f"{-float(pt):g}")
                if not opp:
                    continue
                p = remove_margin_shin({"a": price, "b": opp})["a"]
                lines.append(("spreads", side, pt, p,
                              ((e.odds.get("spreads") or {}).get(side) or {}).get(pt),
                              ru_max(ru, ("spreads", side, pt))))
        if not lines:
            continue
        gid = zlib.crc32((e.event_id or f"{e.home}{e.away}{e.commence}").encode())
        f_home = next((l[3] for l in lines if l[0] == "ml" and l[1] == "home"), None)
        cur = db.execute(
            "INSERT INTO khl_snapshots (taken_at, game_id, home, away, start, m_home, "
            "f_home, m_over55, g_home, g_away, g_confirmed) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now.isoformat(), gid, e.home, e.away, e.commence, None, f_home,
             None, None, None, None))
        sid = cur.lastrowid
        for market, side, point, fair, best, price in lines:
            db.execute("INSERT INTO khl_lines (snapshot_id, game_id, market, side, "
                       "point, fair, best, ru) VALUES (?,?,?,?,?,?,?,?)",
                       (sid, gid, market, side, str(point), fair, best, price))
        db.commit()
        n += 1
    return n
