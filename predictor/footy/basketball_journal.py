"""Журнал NBA: прогнозы, ставки бота, итоги и CLV — как hockey_journal.

В отличие от NHL, закрывающая линия (ESPN BET, запасной вариант — DraftKings
из сводки матча) уже кэшируется в hist/nba для сыгранных матчей, поэтому CLV
считается для каждой сыгранной ставки без повторных снимков:
  * победа — ценовой CLV (кэф совета × честная вероятность закрытия − 1);
  * фора/тотал — ESPN отдаёт только линию (очки), не цены, поэтому считаем
    движение закрытия в очках: положительное = наш кэф был лучше закрытия.

Итоги — бесплатно из scoreboard ESPN (data — NbaData).
"""

from __future__ import annotations

import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS nba_snapshots (
  id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER, home TEXT, away TEXT,
  start TEXT, m_home REAL, f_home REAL
);
CREATE TABLE IF NOT EXISTS nba_lines (
  snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT, point TEXT,
  fair REAL, best REAL, ru REAL
);
CREATE TABLE IF NOT EXISTS nba_picks (
  snapshot_id INTEGER, game_id INTEGER, label TEXT, market TEXT, side TEXT,
  point TEXT, price REAL, prob REAL, model REAL, ev REAL, confidence TEXT,
  advice_top INTEGER DEFAULT 0   -- 1 = топ-2 совета бота; остальные — аналитика
);
CREATE TABLE IF NOT EXISTS nba_results (
  game_id INTEGER PRIMARY KEY, hs INTEGER, as_ INTEGER,
  close_ml_h REAL, close_ml_a REAL, close_spread REAL, close_total REAL,
  p1_h INTEGER, p1_a INTEGER, p2_h INTEGER, p2_a INTEGER,
  p3_h INTEGER, p3_a INTEGER, p4_h INTEGER, p4_a INTEGER
);
"""

QUARTER_COLS = ("p1_h", "p1_a", "p2_h", "p2_a", "p3_h", "p3_a", "p4_h", "p4_a")


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    from . import journal
    db = journal.connect(path or journal.DEFAULT_DB)
    db.executescript(SCHEMA)
    cols = {r[1] for r in db.execute("PRAGMA table_info(nba_picks)")}
    if "advice_top" not in cols:   # все советы в picks; топ-2 бота помечены (19.12)
        db.execute("ALTER TABLE nba_picks ADD COLUMN advice_top INTEGER DEFAULT 0")
        db.execute("UPDATE nba_picks SET advice_top=1")   # старые строки были топ-2
    rcols = {r[1] for r in db.execute("PRAGMA table_info(nba_results)")}
    for c in QUARTER_COLS:   # четверти Q1..Q4 (24.12): старые строки NULL до бэкфилла
        if c not in rcols:
            db.execute(f"ALTER TABLE nba_results ADD COLUMN {c} INTEGER")
    db.commit()
    return db


def fill_quarters(db: sqlite3.Connection, game_id: int, fetch=None) -> bool:
    """Подтянуть четверти ESPN в nba_results; нет данных → False (NULL остаётся)."""
    from .data.nba import fetch_nba_boxscore
    q = (fetch or fetch_nba_boxscore)(game_id)
    if not q:
        return False
    db.execute("UPDATE nba_results SET " + ", ".join(f"{c}=?" for c in QUARTER_COLS)
               + " WHERE game_id=?", (*[q[c] for c in QUARTER_COLS], game_id))
    db.commit()
    return True


def backfill_quarters(db: sqlite3.Connection, fetch=None) -> int:
    """Миграция истории: четверти для всех nba_results без p1_h (ESPN, бесплатно)."""
    rows = db.execute("SELECT game_id FROM nba_results WHERE p1_h IS NULL").fetchall()
    n = 0
    for r in rows:
        try:
            if fill_quarters(db, r["game_id"], fetch=fetch):
                n += 1
        except Exception:
            continue
    return n


def _key(b) -> tuple:
    k = tuple(b.key)
    if len(k) == 4:          # инд. тотал: ('team', home, over, 2.5)
        return k[0], f"{k[1]}_{k[2]}", str(k[3])
    k = k + ("",) * (3 - len(k))
    return k[0], k[1], str(k[2])


MARKETS = {"ml": "Победа", "spreads": "Фора", "totals": "Тотал", "team": "Инд. тотал"}


def record(db: sqlite3.Connection, v, now: Optional[datetime] = None) -> Optional[int]:
    """Снимок разбора (BView). Без линии не пишется — сравнивать не с чем."""
    if not v.line.get("ml") and not v.bets:
        return None
    now = now or datetime.now(timezone.utc)
    g, m = v.game, v.model
    ml = v.line.get("ml") or {}
    cur = db.execute(
        "INSERT INTO nba_snapshots (taken_at, game_id, home, away, start, m_home, f_home) "
        "VALUES (?,?,?,?,?,?,?)",
        (now.isoformat(), g.id, g.home, g.away, g.start, m["p_home"], ml.get("home")))
    sid = cur.lastrowid
    for b in v.bets:
        db.execute("INSERT INTO nba_lines (snapshot_id, game_id, market, side, point, fair, "
                   "best, ru) VALUES (?,?,?,?,?,?,?,?)",
                   (sid, g.id, *_key(b), b.prob, b.best, getattr(b, "ru", None)))
    top_map = {id(b): c for b, c in v.picks}
    for b in v.bets:          # все советы с confidence (19.12); топ-2 бота = advice_top 1
        c = getattr(b, "conf_label", None) or top_map.get(id(b))
        if not c:
            continue        # не совет (не прошёл фильтры repick)
        pr = getattr(b, "pick_price", None) or getattr(b, "ru", None) or b.best
        db.execute("INSERT INTO nba_picks (snapshot_id, game_id, label, market, side, "
                   "point, price, prob, model, ev, confidence, advice_top) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sid, g.id, b.label, *_key(b), pr, b.prob, b.model,
                    b.prob * pr - 1 if pr else None, c, int(id(b) in top_map)))
    db.commit()
    return sid


# ------------------------------------------------------------------ итоги
def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def update_results(db: sqlite3.Connection, data, now: Optional[datetime] = None) -> int:
    """Счёт и закрывающая линия сыгранных матчей журнала (data — NbaData).
    Закрытие кэшируется навсегда, поэтому каждый матч дотащивается один раз."""
    now = now or datetime.now(timezone.utc)
    rows = db.execute(
        "SELECT game_id, MIN(start) AS start FROM nba_snapshots WHERE game_id NOT IN "
        "(SELECT game_id FROM nba_results) GROUP BY game_id").fetchall()
    if not rows:
        return 0
    want = {r["game_id"] for r in rows}
    d0 = min(_parse(r["start"]) for r in rows).date() - timedelta(days=1)
    done = 0
    for i in range(4):                    # окно 4 дня; не найдётся — доживёт в след. запуск
        d = d0 + timedelta(days=i)
        if d > now.date():
            break
        try:
            games = data.day(d)
        except Exception as e:
            print(f"NBA {d}: результаты недоступны ({e})")
            continue
        for g in games:
            if g.id not in want or not g.finished:
                continue
            ln = None
            try:
                ln = data.line(g)
            except Exception:
                pass
            db.execute("INSERT OR REPLACE INTO nba_results (game_id, hs, as_, "
                       "close_ml_h, close_ml_a, close_spread, close_total) "
                       "VALUES (?,?,?,?,?,?,?)",
                       (g.id, g.hs, g.as_,
                        getattr(ln, "ml_home", None), getattr(ln, "ml_away", None),
                        getattr(ln, "spread", None), getattr(ln, "total", None)))
            try:   # четверти Q1..Q4 из ESPN summary (бесплатно); нет → NULL
                fill_quarters(db, g.id)
            except Exception:
                pass
            done += 1
        db.commit()
    return done


def outcome(market: str, side: str, point: str, hs: int, as_: int,
            periods: Optional[tuple] = None,
            team_periods: Optional[tuple] = None) -> Optional[int]:
    """+1 выигрыш, 0 возврат (целая линия), −1 проигрыш. ОТ включён в счёт.
    Четверти (totals_qN/spreads_qN, 24.12): periods=(Q1..Q4 тоталы) и/или
    team_periods=(p1_h,p1_a,…); без данных — None (не грейдим)."""
    sgn = lambda x: (x > 0) - (x < 0)
    if market == "ml":
        return 1 if (hs > as_) == (side == "home") else -1
    try:
        x = float(point)
    except (TypeError, ValueError):
        return None          # legacy-строки без числовой линии — не грейдим
    if market == "totals":
        return sgn(hs + as_ - x) * (1 if side == "over" else -1)
    if market == "spreads":
        diff = hs - as_ if side == "home" else as_ - hs
        return sgn(diff + x)
    m = re.fullmatch(r"(totals|spreads)_q([1-4])", market)
    if m:
        q = int(m.group(2))
        if team_periods and len(team_periods) >= 2 * q \
                and team_periods[(q - 1) * 2] is not None:
            th, ta = team_periods[(q - 1) * 2], team_periods[(q - 1) * 2 + 1]
        elif periods and len(periods) >= q and periods[q - 1] is not None \
                and m.group(1) == "totals":
            th = ta = None
            tot = periods[q - 1]
            return sgn(tot - x) * (1 if side == "over" else -1)
        else:
            return None
        if m.group(1) == "totals":
            return sgn(th + ta - x) * (1 if side == "over" else -1)
        diff = th - ta if side == "home" else ta - th
        return sgn(diff + x)
    if market == "team":
        if "_" not in side:
            return None
        team, ou = side.split("_")
        return sgn((hs if team == "home" else as_) - x) * (1 if ou == "over" else -1)
    if market == "combo":
        # совместный исход одной строкой: «<home|away>_win_and_<over|under>» +
        # линия в point; луз любой части = луз, push части при выигрыше другой
        # = возврат (целая линия), иначе выигрыш только при обеих плюс-частях
        m = re.fullmatch(r"(home|away)_win_and_(over|under)", side)
        if not m:
            return None
        team, ou = m.groups()
        win = 1 if (hs > as_) == (team == "home") else -1
        tot = sgn(hs + as_ - x) * (1 if ou == "over" else -1)
        if win < 0 or tot < 0:
            return -1
        return 1 if tot > 0 else 0
    return None


def _novig(h: float, a: float) -> float:
    return (1 / h) / (1 / h + 1 / a)


# ------------------------------------------------------------------ отчёт
def report(db: sqlite3.Connection) -> dict:
    """Log-loss победы (первый снимок по матчу) и итоги ставок бота.

    Ставка по матчу учитывается один раз — первая рекомендация (как в журнале
    футбола и NHL: прогноз, доступный заранее)."""
    rows = db.execute(
        "SELECT s.*, r.hs, r.as_ FROM nba_snapshots s JOIN nba_results r USING (game_id) "
        "WHERE s.id = (SELECT MIN(id) FROM nba_snapshots s2 WHERE s2.game_id = s.game_id)"
    ).fetchall()
    ll: Dict[str, list] = {"model": [], "line": []}
    for r in rows:
        y = r["hs"] > r["as_"]
        for k, col in (("model", "m_home"), ("line", "f_home")):
            p = r[col]
            if p is not None:
                p = min(max(p, 1e-6), 1 - 1e-6)
                ll[k].append(-math.log(p if y else 1 - p))
    picks = db.execute(
        "SELECT p.*, s.taken_at, s.start, r.hs, r.as_, r.close_ml_h, r.close_ml_a, "
        "r.close_spread, r.close_total FROM nba_picks p "
        "JOIN nba_snapshots s ON s.id = p.snapshot_id JOIN nba_results r USING (game_id) "
        "WHERE p.snapshot_id = (SELECT MIN(p2.snapshot_id) FROM nba_picks p2 "
        "WHERE p2.game_id = p.game_id AND p2.market = p.market AND p2.side = p.side "
        "AND p2.point = p.point) AND p.advice_top = 1").fetchall()
    pnl, clv, moves, by_conf = [], [], [], {}
    for p in picks:
        o = outcome(p["market"], p["side"], p["point"], p["hs"], p["as_"])
        if o is None or not p["price"]:
            continue
        r = p["price"] - 1 if o > 0 else 0.0 if o == 0 else -1.0
        pnl.append(r)
        cf0 = p["confidence"] or ""
        c = "средняя" if cf0.startswith("средняя") else "можно (маржа)" if \
            cf0.startswith("можно") else "низкая"
        by_conf.setdefault(c, []).append(r)
        if p["market"] == "ml" and p["close_ml_h"] and p["close_ml_a"]:
            q = _novig(p["close_ml_h"], p["close_ml_a"])
            clv.append(p["price"] * (q if p["side"] == "home" else 1 - q) - 1)
        elif p["market"] == "spreads" and p["close_spread"] is not None:
            pt = float(p["point"])
            moves.append(pt - p["close_spread"] if p["side"] == "home"
                         else pt + p["close_spread"])
        elif p["market"] == "totals" and p["close_total"] is not None:
            pt = float(p["point"])
            moves.append(p["close_total"] - pt if p["side"] == "over"
                         else pt - p["close_total"])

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
        "move_n": len(moves), "move_mean": avg(moves),
        "move_beat": (sum(1 for m in moves if m > 0) / len(moves)) if moves else None,
        "snapshots": db.execute("SELECT COUNT(*) FROM nba_snapshots").fetchone()[0],
        "picks_total": db.execute("SELECT COUNT(*) FROM nba_picks").fetchone()[0],
    }


def by_market(db: sqlite3.Connection, lo: float = 0.5, hi: float = 0.9) -> Dict[str, dict]:
    """Разрез по рынкам (первый снимок матча с кэфом конторы):
      * калибровка: средний честный шанс против доли выигрышей на линиях lo–hi;
      * тень Пари: ставка 1 ед. на каждый исход, где кэф Пари/Фонбета ≥ «брать от»
        (как у банка), — ROI против закрывающей линии ESPN BET/DraftKings."""
    from .value import min_price
    rows = db.execute(
        "SELECT l.*, s.taken_at, s.start, r.hs, r.as_ FROM nba_lines l "
        "JOIN nba_snapshots s ON s.id = l.snapshot_id JOIN nba_results r USING (game_id) "
        "WHERE l.snapshot_id = (SELECT MIN(s2.id) FROM nba_snapshots s2 "
        "WHERE s2.game_id = l.game_id)").fetchall()
    out: Dict[str, dict] = {}
    for r in rows:
        p = r["fair"]
        if p is None or not lo <= p <= hi:
            continue
        o = outcome(r["market"], r["side"], r["point"], r["hs"], r["as_"])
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
    res = {}
    for k, m in out.items():
        b = m["bets"]
        res[k] = {"n": m["n"], "pred": m["p"] / m["n"] if m["n"] else None,
                  "hit": m["w"] / m["n"] if m["n"] else None,
                  "bets": len(b), "roi": sum(b) / len(b) if b else None}
    return res


def render_markets(ms: Dict[str, dict]) -> List[str]:
    if not ms:
        return []
    pc = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    out = ["", "По рынкам (линии с шансом 50–90%):",
           "  рынок      линий  шанс→факт   ставок Пари  ROI"]
    for k in MARKETS:
        m = ms.get(k)
        if not m:
            continue
        ph = (f"{m['pred'] * 100:.0f}→{m['hit'] * 100:.0f}%" if m["n"] else "—")
        out.append(f"  {MARKETS[k]:<10} {m['n']:>5}  {ph:<10} {m['bets']:>6}       {pc(m['roi'])}")
    return out


def render_report(rep: dict) -> str:
    f = lambda x: "—" if x is None else f"{x:.4f}"
    pc = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    lines = ["ЖУРНАЛ NBA",
             f"Снимков: {rep['snapshots']}, сыгранных матчей: {rep['matches']}"]
    if rep["matches"]:
        ll, n = rep["logloss"], rep["logloss_n"]
        lines += ["", "Победа (log-loss, меньше — лучше):",
                  f"  модель            {f(ll['model'])}  [{n['model']}]",
                  f"  линия на снимке   {f(ll['line'])}  [{n['line']}]"]
    lines += ["", f"Ставки бота (✅): записано {rep['picks_total']}, сыграно {rep['picks']}, "
                  f"ROI {pc(rep['roi'])}"]
    for c, (k, r) in sorted(rep["by_conf"].items()):
        lines.append(f"  уверенность {c}: {k} ставок, ROI {pc(r)}")
    if rep["clv_n"]:
        lines.append(f"CLV по победе: {rep['clv_mean'] * 100:+.2f}% в среднем, лучше закрытия в "
                     f"{rep['clv_beat'] * 100:.0f}% случаев ({rep['clv_n']} ставок)")
    if rep["move_n"]:
        lines.append(f"Движение закрытия по форам/тоталам: в среднем {rep['move_mean']:+.2f} "
                     f"очка, наш кэф лучше закрытия в {rep['move_beat'] * 100:.0f}% случаев "
                     f"({rep['move_n']} ставок)")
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
        entries.append({"home": g.home, "away": g.away, "start": st.isoformat()})
        try:
            v = service.analyze(g)
            try:   # shadow-советы (stake=0) для утренней аналитики; сбой не ломает снимок
                from . import real_bets as rb
                rb.record_shadow(db, v, "nba", now)
            except Exception as e:
                print(f"NBA shadow: {e}")
            if record(db, v, now):
                n += 1
        except Exception as e:
            print(f"NBA {g.home} — {g.away}: {e}")
    if entries:
        # shadow-форма NBA: отображение, не расчёт; сбой не ломает снимок
        try:
            from . import team_form
            team_form.fill_nba_team_form(db, entries, now=now)
        except Exception as e:
            print(f"nba_team_form: {type(e).__name__}: {e}")
        try:   # us-БК: только фикс-снимок 21:00 МСК (+3 кредита), справка best_price
            from . import us_odds
            us_odds.collect(db, now=now)
        except Exception as e:
            print(f"us_odds: {type(e).__name__}: {e}")
    return n
