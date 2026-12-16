"""Журнал советов по ставкам и зашедших событий песочницы.

Пишет в таблицу betting_journal:
  * tip — каждый совет модели (архив picks: footy, value, bank, paper);
  * sandbox_win / sandbox_loss / sandbox_void — рассчитанные купоны песочницы
    (все зашедшие события песка сохраняются отдельной строкой с выплатой).

Синхронизация идемпотентна (UNIQUE(kind, ref_id)) и запускается автоматически
из sandbox.settle() и sandbox.autobet(), а также при показе отчёта:
  python -m footy tips-journal [--days 30] [--limit 15]
  python -m footy sandbox journal
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from . import picks

TIP_SOURCES = ("footy", "value", "bank", "paper")
SB_KINDS = {"won": "sandbox_win", "lost": "sandbox_loss", "void": "sandbox_void"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS betting_journal (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  event_date TEXT,
  kind TEXT NOT NULL,
  source TEXT,
  ref_id INTEGER,
  coupon_id INTEGER,
  uid INTEGER,
  sport TEXT, competition TEXT, kickoff TEXT,
  home TEXT, away TEXT, bet TEXT,
  prob REAL, price REAL, stake REAL, payout REAL, profit REAL,
  status TEXT, result REAL,
  note TEXT,
  UNIQUE(kind, ref_id)
);
CREATE INDEX IF NOT EXISTS betting_journal_kind_ts ON betting_journal(kind, ts DESC);
CREATE INDEX IF NOT EXISTS betting_journal_kickoff ON betting_journal(kickoff);
CREATE TABLE IF NOT EXISTS daily_risk_log (
  day TEXT NOT NULL,
  scope TEXT NOT NULL,
  n INTEGER, won INTEGER, staked REAL, payout REAL, profit REAL,
  bankroll REAL, bank_pct REAL, roi REAL,
  updated_at TEXT,
  PRIMARY KEY (day, scope)
);
"""

SPORT_SCOPE = {"hockey": "NHL", "basketball": "NBA", "football": "football"}


def connect(path: Optional[str] = None):
    db = picks.connect(path)
    db.executescript(SCHEMA)
    return db


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tip_profit(p) -> Optional[float]:
    if p["result"] is None or not p["price"]:
        return None
    stake = p["stake"] or 1.0     # совет без суммы — флэт 1 ед., как в picks.report
    if p["result"] == 1:
        return round(stake * (p["price"] - 1.0), 2)
    if p["result"] == 0.5:
        return 0.0
    if p["result"] == 0:
        return round(-stake, 2)
    return None


def log_tip(db, pick_id: int, stamp: Optional[str] = None) -> bool:
    """Записывает один новый совет модели в журнал (вызывается из picks.add_pick)."""
    db.executescript(SCHEMA)
    p = db.execute("SELECT * FROM picks WHERE id=?", (pick_id,)).fetchone()
    if p is None or p["source"] not in TIP_SOURCES:
        return False
    cur = db.execute(
        "INSERT OR IGNORE INTO betting_journal (ts, event_date, kind, source, ref_id, "
        "coupon_id, sport, competition, kickoff, home, away, bet, prob, price, stake, "
        "profit, status, result, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (stamp or _now(), p["created_at"], "tip", p["source"], p["id"], p["coupon_id"],
         p["sport"], p["competition"], p["kickoff"], p["home"], p["away"], p["bet"],
         p["prob"], p["price"], p["stake"], _tip_profit(p), p["status"], p["result"],
         p["note"]))
    return cur.rowcount > 0


def sync(db, now: Optional[datetime] = None) -> dict:
    """Добавляет в журнал новые советы модели и рассчитанные ставки песочницы.

    Заодно обновляет исходы уже записанных советов, когда матчи сыграны."""
    db.executescript(SCHEMA)
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    qmarks = ",".join("?" * len(TIP_SOURCES))
    new_tips = db.execute(
        f"SELECT id FROM picks WHERE source IN ({qmarks}) "
        "AND id NOT IN (SELECT ref_id FROM betting_journal WHERE kind='tip')",
        TIP_SOURCES).fetchall()
    for p in new_tips:
        log_tip(db, p["id"], stamp)
    for p in db.execute(
            f"SELECT * FROM picks WHERE source IN ({qmarks}) AND result IS NOT NULL",
            TIP_SOURCES).fetchall():
        db.execute(
            "UPDATE betting_journal SET result=?, profit=?, status=? "
            "WHERE kind='tip' AND ref_id=?",
            (p["result"], _tip_profit(p), p["status"], p["id"]))

    n_sb = 0
    try:
        new_sb = db.execute(
            "SELECT b.*, a.name AS uname FROM sb_bets b "
            "LEFT JOIN sb_accounts a ON a.uid=b.uid "
            "WHERE b.status != 'open' AND b.id NOT IN "
            "(SELECT ref_id FROM betting_journal WHERE kind IN ('sandbox_win','sandbox_loss','sandbox_void'))"
        ).fetchall()
    except Exception:
        new_sb = []         # таблицы песочницы ещё не созданы в этой базе
    for b in new_sb:
        legs = db.execute(
            "SELECT sport, competition, kickoff, home, away, bet, price, result "
            "FROM picks WHERE coupon_id=? ORDER BY kickoff", (b["coupon_id"],)).fetchall()
        if not legs:
            continue
        desc = " + ".join(f"{l['home']}—{l['away']}: {l['bet']} @{l['price']:g}" for l in legs)
        payout = b["payout"] or 0.0
        profit = round(payout - b["stake"], 2)
        db.execute(
            "INSERT OR IGNORE INTO betting_journal (ts, event_date, kind, source, ref_id, "
            "coupon_id, uid, sport, competition, kickoff, home, away, bet, price, stake, "
            "payout, profit, status, result, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (stamp, b["settled_at"] or b["created"], SB_KINDS[b["status"]], "sandbox",
             b["id"], b["coupon_id"], b["uid"], legs[0]["sport"], legs[0]["competition"],
             legs[0]["kickoff"] or b["created"],
             legs[0]["home"], legs[0]["away"], desc, b["price"], b["stake"], payout,
             profit, b["status"], 1.0 if b["status"] == "won" else 0.0, b["uname"] or ""))
        n_sb += 1
    db.commit()
    return {"tips": len(new_tips), "sandbox": n_sb}


def _roi(rows) -> Optional[float]:
    staked = sum(r["stake"] or 0.0 for r in rows if r["stake"])
    if not staked:
        return None
    prof = sum(r["profit"] or 0.0 for r in rows)
    return prof / staked


def report(db, days: int = 30, limit: int = 15,
           now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    added = sync(db, now)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")

    tip_rows = db.execute(
        "SELECT * FROM betting_journal WHERE kind='tip' AND event_date >= ? "
        "ORDER BY id DESC", (since,)).fetchall()
    by_source: Dict[str, dict] = {}
    for r in tip_rows:
        s = by_source.setdefault(r["source"], {"n": 0, "open": 0, "won": 0, "settled": 0,
                                               "stake": 0.0, "profit": 0.0})
        s["n"] += 1
        if r["result"] is None or r["result"] < 0:
            s["open"] += 1
            continue
        if r["price"]:
            s["settled"] += 1
            s["won"] += 1 if r["result"] == 1 else 0
            s["stake"] += r["stake"] or 1.0
            s["profit"] += r["profit"] or 0.0
    for s in by_source.values():
        s["hit"] = s["won"] / s["settled"] if s["settled"] else None
        s["roi"] = s["profit"] / s["stake"] if s["stake"] else None

    recent_tips = [dict(r) for r in db.execute(
        "SELECT * FROM betting_journal WHERE kind='tip' ORDER BY id DESC LIMIT ?",
        (limit,)).fetchall()]
    wins = [dict(r) for r in db.execute(
        "SELECT * FROM betting_journal WHERE kind='sandbox_win' ORDER BY event_date DESC, id DESC "
        "LIMIT ?", (limit,)).fetchall()]
    sb_counts = {r["kind"]: r["n"] for r in db.execute(
        "SELECT kind, COUNT(*) AS n FROM betting_journal WHERE kind LIKE 'sandbox_%' "
        "GROUP BY kind").fetchall()}
    sb_totals = db.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(stake),0) AS stake, "
        "COALESCE(SUM(payout),0) AS payout, COALESCE(SUM(profit),0) AS profit "
        "FROM betting_journal WHERE kind IN ('sandbox_win','sandbox_loss','sandbox_void')").fetchone()
    try:
        open_sb = db.execute("SELECT COUNT(*) FROM sb_bets WHERE status='open'").fetchone()[0]
    except Exception:
        open_sb = 0
    return {
        "added": added, "days": days,
        "tips_total": len(tip_rows), "tips_by_source": by_source,
        "recent_tips": recent_tips,
        "sandbox_wins": wins, "sandbox_counts": sb_counts,
        "sandbox_open": open_sb,
        "sandbox_stake": sb_totals["stake"], "sandbox_payout": sb_totals["payout"],
        "sandbox_profit": sb_totals["profit"],
        "sandbox_roi": sb_totals["profit"] / sb_totals["stake"] if sb_totals["stake"] else None,
    }


def _default_bankroll(db) -> Optional[float]:
    try:
        r = db.execute("SELECT v FROM settings WHERE k='bankroll'").fetchone()
        if r and r["v"]:
            import json
            return float(json.loads(r["v"]).get("amount") or 0) or None
    except Exception:
        pass
    return None


def daily_pnl(db, days: int = 7, bankroll: Optional[float] = None,
              now: Optional[datetime] = None) -> List[dict]:
    """Жёсткий дневной реестр реальных результатов: P&L по NHL / NBA / футболу
    и общий итог дня. Ставки контура (value/bank) — по фактическому стейку
    купона, советы без купона — флэтом 1 ед. Сохраняется в daily_risk_log."""
    sync(db, now)
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).date().isoformat()
    bank = bankroll if bankroll is not None else _default_bankroll(db)
    buckets: Dict[tuple, dict] = {}

    def add(day: str, scope: str, won: bool, stake: float, payout: float,
            flat: bool = False) -> None:
        b = buckets.setdefault((day, scope), {"day": day, "scope": scope, "n": 0,
                                              "won": 0, "staked": 0.0, "payout": 0.0,
                                              "flat_n": 0})
        b["n"] += 1
        b["won"] += 1 if won else 0
        b["staked"] += stake
        b["payout"] += payout
        if flat:
            b["flat_n"] += 1

    for c in db.execute(
            "SELECT * FROM coupons WHERE source IN ('value','bank') AND result IS NOT NULL "
            "AND substr(COALESCE(settled_at, created_at),1,10) >= ? "
            "ORDER BY COALESCE(settled_at, created_at), id", (since,)).fetchall():
        legs = db.execute("SELECT sport FROM picks WHERE coupon_id=?",
                          (c["id"],)).fetchall()
        if not legs:
            continue
        scopes = {SPORT_SCOPE.get(l["sport"], l["sport"] or "other") for l in legs}
        scope = next(iter(scopes)) if len(scopes) == 1 else "multi"
        day = (c["settled_at"] or c["created_at"])[:10]
        stake = float(c["stake"] or 0.0)
        payout = float(c["payout"] or 0.0)
        if stake > 0:
            add(day, scope, (c["result"] or 0) >= 1, stake, payout)

    for p in db.execute(
            "SELECT * FROM picks WHERE source IN ('footy','paper') AND coupon_id IS NULL "
            "AND result IN (0, 0.5, 1) AND price IS NOT NULL "
            "AND substr(COALESCE(settled_at, created_at),1,10) >= ?", (since,)).fetchall():
        day = (p["settled_at"] or p["created_at"])[:10]
        prof = _tip_profit(p) or 0.0
        add(day, SPORT_SCOPE.get(p["sport"], p["sport"] or "other"),
            p["result"] == 1, 1.0, 1.0 + prof, flat=True)

    out: List[dict] = []
    stamp = _now()
    for day in sorted({d for d, _ in buckets}, reverse=True):
        rows = [buckets[k] for k in sorted(buckets) if k[0] == day]
        tot = {"day": day, "scope": "total", "n": 0, "won": 0, "staked": 0.0,
               "payout": 0.0, "flat_n": 0}
        for r in rows:
            for k in ("n", "won", "staked", "payout", "flat_n"):
                tot[k] += r[k]
        for r in rows + [tot]:
            r["profit"] = round(r["payout"] - r["staked"], 4)
            r["hit"] = r["won"] / r["n"] if r["n"] else None
            real_staked = r["staked"] - r["flat_n"]
            r["roi"] = r["profit"] / real_staked if real_staked > 0 else None
            r["bankroll"] = bank
            r["bank_pct"] = r["profit"] / bank if bank else None
            db.execute(
                "INSERT OR REPLACE INTO daily_risk_log (day, scope, n, won, staked, payout, "
                "profit, bankroll, bank_pct, roi, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (day, r["scope"], r["n"], r["won"], round(real_staked, 2),
                 round(r["payout"] - r["flat_n"], 2), r["profit"], bank, r["bank_pct"], r["roi"], stamp))
        out.append({"day": day, "scopes": rows, "total": tot})
    db.commit()
    return out


def render_daily(days_rows: List[dict]) -> str:
    """Отчёт по дневному реестру: как дисперсия одного вида спорта перекрывается
    другим при жёстких лимитах ставки."""
    if not days_rows:
        return "📊 Реальных рассчитанных результатов за период пока нет."
    icons = {"NHL": "🏒", "NBA": "🏀", "football": "⚽", "multi": "🎰", "other": "•"}
    lines = ["📊 РЕАЛЬНЫЕ РЕЗУЛЬТАТЫ ПО ДНЯМ (P&L)"]
    for d in days_rows:
        lines.append(f"\n{d['day']}:")
        for r in d["scopes"]:
            hit = f"{r['won']}/{r['n']} ({_pct(r['hit'], False)})"
            pnl = (f"{_pct(r['bank_pct'])} банка" if r["bank_pct"] is not None
                   else f"{r['profit']:+.2f} ед. (ROI {_pct(r['roi'])})")
            lines.append(f"  {icons.get(r['scope'], '•')} {r['scope']:<8} {hit:<16} · P&L {pnl}")
        t = d["total"]
        pnl_t = (f"{_pct(t['bank_pct'])} банка" if t["bank_pct"] is not None
                 else f"{t['profit']:+.2f} ед. (ROI {_pct(t['roi'])})")
        vol = f"оборот {t['staked'] - t['flat_n']:.0f} ₽"
        if t["flat_n"]:
            vol += f" + {t['flat_n']} флэт-советов"
        lines.append(f"  ИТОГО: {t['won']}/{t['n']} · {vol} · P&L {pnl_t}")
    return "\n".join(lines)


def alerts_block(db, now: Optional[datetime] = None,
                 bankroll: Optional[float] = None) -> Optional[str]:
    """Блок итогов для утренних алертов (daily_alerts): последний рассчитанный
    день по видам спорта, итог за 7 дней и заход/ROI по контурам советов.
    None — если рассчитанных результатов ещё нет."""
    now = now or datetime.now(timezone.utc)
    days = daily_pnl(db, days=7, bankroll=bankroll, now=now)
    if not days:
        return None
    icons = {"NHL": "🏒", "NBA": "🏀", "football": "⚽", "multi": "🎰", "other": "•"}
    d = days[0]
    lines = [f"📊 *Итоги дня {d['day']}*"]
    for r in d["scopes"]:
        pnl = (f"{_pct(r['bank_pct'])} банка" if r["bank_pct"] is not None
               else f"{r['profit']:+.2f} ед.")
        lines.append(f"{icons.get(r['scope'], '•')} {r['scope']}: {r['won']}/{r['n']} · P&L {pnl}")
    t = d["total"]
    pnl = (f"{_pct(t['bank_pct'])} банка" if t["bank_pct"] is not None
           else f"{t['profit']:+.2f} ед.")
    lines.append(f"Итого: {t['won']}/{t['n']} · P&L {pnl}")

    n = sum(x["total"]["n"] for x in days)
    won = sum(x["total"]["won"] for x in days)
    profit = sum(x["total"]["profit"] for x in days)
    staked = sum(x["total"]["staked"] - x["total"]["flat_n"] for x in days)
    bank = bankroll if bankroll is not None else t["bankroll"]
    pnl7 = f"{_pct(profit / bank)} банка" if bank else f"{profit:+.2f} ед."
    roi7 = f" · ROI {_pct(profit / staked)}" if staked > 0 else ""
    lines += ["", f"*За 7 дней:* {won}/{n} · P&L {pnl7}{roi7}"]

    rep = report(db, days=7, limit=1, now=now)
    names = {"footy": "разборы бота", "value": "value-контур",
             "bank": "виртуальный банк", "paper": "бумажный контур"}
    src = []
    for s in TIP_SOURCES:
        v = rep["tips_by_source"].get(s)
        if not v:
            continue
        line = f"• {names[s]}: {v['n']} сов."
        if v["open"]:
            line += f" (открыто {v['open']})"
        if v["hit"] is not None:
            line += f", заход {_pct(v['hit'], False)}"
        if v["roi"] is not None:
            line += f", ROI {_pct(v['roi'])}"
        src.append(line)
    if src:
        lines += ["", "*Контуры за 7 дней:*"] + src
    return "\n".join(lines)


def _pct(x: Optional[float], signed: bool = True) -> str:
    return "—" if x is None else f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"


def render(rep: dict) -> str:
    lines = ["📒 ЖУРНАЛ СОВЕТОВ И ПЕСОЧНИЦЫ",
             f"Советов модели за {rep['days']} дн.: {rep['tips_total']}"]
    names = {"footy": "разборы бота", "value": "value-контур НХЛ/НБА",
             "bank": "виртуальный банк", "paper": "бумажный контур"}
    for src, s in rep["tips_by_source"].items():
        hit = f" · заход {_pct(s['hit'], False)}" if s["hit"] is not None else ""
        roi = f" · ROI {_pct(s['roi'])}" if s["roi"] is not None else ""
        lines.append(f"  {names.get(src, src)}: {s['n']} (открыто {s['open']}){hit}{roi}")

    if rep["recent_tips"]:
        lines += ["", "Последние советы:"]
        for t in rep["recent_tips"]:
            mark = "⏳" if t["result"] is None else "✅" if t["result"] == 1 else \
                "↩️" if t["result"] == 0.5 else "❌"
            pr = f" шанс {t['prob'] * 100:.0f}%" if t["prob"] else ""
            price = f" @{t['price']:.2f}" if t["price"] else ""
            lines.append(f"  {mark} [{t['source']}] {t['home']} — {t['away']}: "
                         f"{t['bet']}{price}{pr}")

    c = rep["sandbox_counts"]
    lines += ["", f"🎰 Песочница: зашло {c.get('sandbox_win', 0)}, "
                  f"проиграно {c.get('sandbox_loss', 0)}, возвратов {c.get('sandbox_void', 0)}, "
                  f"в игре {rep['sandbox_open']}",
              f"Оборот {rep['sandbox_stake']:.0f} → выплаты {rep['sandbox_payout']:.0f} · "
              f"P&L {rep['sandbox_profit']:+.0f} · ROI {_pct(rep['sandbox_roi'])}"]
    if rep["sandbox_wins"]:
        lines += ["", "Последние зашедшие события в песке:"]
        for w in rep["sandbox_wins"]:
            who = "Claude 🤖" if w["uid"] == 0 else (w["note"] or f"uid {w['uid']}")
            dt = (w["event_date"] or "")[:16].replace("T", " ")
            lines.append(f"  ✅ {dt} · {who} · {w['stake']:g} × {w['price']:.2f} → "
                         f"{w['payout'] or 0:.0f} ({w['profit'] or 0:+.0f})")
            lines.append(f"     {w['bet']}")
    return "\n".join(lines)
