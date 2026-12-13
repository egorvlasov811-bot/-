"""Дашборд метрик: свод журналов, архива ставок, банка, лаборатории, ролей.

Собирается из локальной SQLite (footy.db). Каждый блок независим: упавший
источник даёт {"error": ...}, а не роняет страницу. Отдаётся вебом:
GET /api/dashboard (см. web.py), страница — /dashboard.
"""

from __future__ import annotations

from typing import Optional

JOURNALS = ("football", "nhl", "nba")


def _safe(fn):
    try:
        return fn()
    except Exception as e:            # блок не должен ронять остальные
        return {"error": f"{type(e).__name__}: {e}"}


def _vbank(db_path) -> dict:
    from . import vbank
    db = vbank.connect(db_path)
    st = vbank.state(db)
    settled = st["settled"]
    staked = sum(c["stake"] for c in settled)
    pnl = sum((c["payout"] or 0) - c["stake"] for c in settled)
    return {"bank": st["bank"], "free": st["free"], "locked": st["locked"],
            "target": vbank.TARGET, "start": vbank.START,
            "progress": st["bank"] / vbank.TARGET,
            "settled": len(settled), "pending": len(st["pending"]),
            "turnover": staked, "pnl": pnl,
            "roi": pnl / staked if staked else None}


def _picks(db) -> dict:
    rows = db.execute("SELECT sport, result, prob, price FROM picks "
                      "WHERE result IN (0,1) AND prob IS NOT NULL").fetchall()
    n = len(rows)
    if not n:
        return {"n": 0}
    won = sum(r["result"] for r in rows)
    exp = sum(r["prob"] for r in rows)
    pnl = sum((r["price"] - 1) if r["result"] and r["price"] else
              (-1 if r["price"] else 0) for r in rows)
    brier = sum((r["prob"] - r["result"]) ** 2 for r in rows) / n
    by_sport: dict = {}
    for r in rows:
        s = by_sport.setdefault(r["sport"] or "football", [0, 0, 0.0])
        s[0] += 1
        s[1] += r["result"]
        s[2] += r["prob"]
    return {"n": n, "hit": won / n, "expected": exp / n, "roi": pnl / n,
            "brier": brier,
            "by_sport": {k: {"n": v[0], "hit": v[1] / v[0], "expected": v[2] / v[0]}
                         for k, v in by_sport.items()}}


def _my_sandbox(db) -> dict:
    """Песочница пользователя (miniapp): счета и ставки виртуальными монетами."""
    from .sandbox import START as SB_START
    accs = [{"name": r["name"], "balance": r["balance"], "resets": r["resets"]}
            for r in db.execute("SELECT name, balance, resets FROM sb_accounts "
                                "ORDER BY balance DESC")]
    st = {r["status"]: {"n": r["n"], "stake": r["stake"] or 0, "payout": r["payout"] or 0}
          for r in db.execute("SELECT status, COUNT(*) n, SUM(stake) stake, "
                              "SUM(payout) payout FROM sb_bets GROUP BY status")}
    return {"start": SB_START, "accounts": accs, "by_status": st,
            "bets": sum(s["n"] for s in st.values())}


def _roles() -> dict:
    from . import roles
    cfg = roles.load()
    golden, anti = [], []
    for sport in ("nba", "nhl"):
        for team, slots in (cfg.get(sport) or {}).items():
            for slot, s in slots.items():
                venue, role = slot.split("_")
                mark = roles.role_mark(sport, team, venue, role, cfg)
                if not mark:
                    continue
                entry = {"sport": sport, "team": team, "slot": slot,
                         "hit": s.get("hit"), "n": s.get("n"), "src": s.get("src")}
                (golden if mark["cls"] == "golden" else anti).append(entry)
    return {"golden": golden, "anti": anti}


def collect(db_path: Optional[str] = None) -> dict:
    from . import journal
    path = db_path or journal.DEFAULT_DB
    db = journal.connect(path)
    out = {"db": path}

    from . import journal as fj
    out["football"] = _safe(lambda: fj.report(db))
    out["calibration"] = _safe(lambda: fj.calibration(db))

    from . import hockey_journal as hj
    hdb = hj.connect(path)
    out["nhl"] = _safe(lambda: hj.report(hdb))

    from . import basketball_journal as bj
    bdb = bj.connect(path)
    out["nba"] = _safe(lambda: bj.report(bdb))

    out["vbank"] = _safe(lambda: _vbank(path))
    out["my_sandbox"] = _safe(lambda: _my_sandbox(db))
    out["picks"] = _safe(lambda: _picks(db))

    from . import sandbox
    out["lab"] = _safe(lambda: {"text": sandbox.lab_report(db)})

    from .cards import _blocked_segments
    out["blocked"] = _safe(_blocked_segments)
    out["roles"] = _safe(_roles)
    return out
