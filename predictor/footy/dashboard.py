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


def _markets(db) -> List[dict]:
    """Все время по рынкам и сторонам: закрытые билеты с кэфом, разрез
    «спорт × рынок»: +/−/возврат, проход, средний кэф, средний шанс, итог (ед.)."""
    rows = db.execute(
        "SELECT sport, grp, COUNT(*) n, "
        "SUM(result=1) w, SUM(result=0) l, SUM(result=0.5) p, "
        "AVG(price) avg_price, AVG(prob) avg_prob, "
        "SUM(CASE WHEN result=1 THEN price-1 WHEN result=0.5 THEN 0 ELSE -1 END) pnl "
        "FROM picks WHERE price IS NOT NULL AND result IS NOT NULL AND grp != '' "
        "GROUP BY sport, grp HAVING n >= 3 ORDER BY pnl DESC").fetchall()
    return [{"sport": r["sport"] or "football", "grp": r["grp"], "n": r["n"],
             "w": r["w"], "l": r["l"], "p": r["p"] or 0,
             "avg_price": r["avg_price"], "avg_prob": r["avg_prob"],
             "pnl": r["pnl"]} for r in rows]


def _sel_label(market: str, side: str, point: str, home: str, away: str) -> str:
    from .hockey import reg_label
    name = lambda s: home if s == "home" else away
    if market == "ml":
        return f"Победа {name(side)}"
    if market == "totals":
        return f"{'ТБ' if side == 'over' else 'ТМ'} {point}"
    if market == "spreads":
        return f"Фора {name(side)} {float(point):+g}"
    if market == "team":
        who, ou = side.split("_", 1)
        return reg_label((market, who, ou, point), home, away)
    key = {"reg1x2": (market, side), "regdc": (market, side),
           "regtot": (market, side, point), "regsp": (market, side, point)}
    return reg_label(key[market], home, away)


def _selections(db) -> List[dict]:
    """Отобранные котировки: из последнего снимка каждого предстоящего матча
    основной выбор — самый вероятный исход (максимальный честный шанс);
    тень: value (лучший EV) и риск (лучший EV при шансе ≤55%)."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    from .value import min_price
    out: List[dict] = []
    for sport, (s_t, l_t) in (("hockey", ("nhl_snapshots", "nhl_lines")),
                              ("basketball", ("nba_snapshots", "nba_lines"))):
        try:
            rows = [dict(r) for r in db.execute(
                f"SELECT l.game_id, l.market, l.side, l.point, l.fair, l.best, l.ru, "
                f"s.taken_at, s.start, s.home, s.away FROM {l_t} l JOIN {s_t} s "
                f"ON s.id = l.snapshot_id WHERE l.ru IS NOT NULL AND s.id IN ("
                f"SELECT MAX(id) FROM {s_t} GROUP BY game_id) ORDER BY s.start")]
        except Exception:
            continue            # таблиц вида спорта нет — блок просто пуст
        games: dict = {}
        for r in rows:
            games.setdefault((r["home"], r["away"], r["start"]), []).append(r)
        for (home, away, start), rs in sorted(games.items(), key=lambda kv: kv[0][2]):
            live = [r for r in rs if r["fair"] and 0.35 <= r["fair"] <= 0.9]
            for r in live:
                r["ev"] = r["fair"] * r["ru"] - 1
            live.sort(key=lambda r: -r["ev"])
            if not live or live[0]["ev"] < -0.05:
                continue
            taken = datetime.fromisoformat(live[0]["taken_at"].replace("Z", "+00:00"))
            age = max(0, int((now - taken).total_seconds() // 60))
            # основной выбор — самый вероятный исход в рабочей зоне кэфа
            # (1.20–2.50): сверху «железные» ноги с копеечной ценой не берём
            pool = [r for r in live if r["ru"] and 1.2 <= r["ru"] <= 2.5]
            main = max(pool or live, key=lambda r: r["fair"])
            ml = {r["side"]: r for r in rs if r["market"] == "ml" and r["fair"]}
            fav_side = max(ml, key=lambda s: ml[s]["fair"]) if ml else None

            def pack(r, shadow=False):
                price = r["ru"]
                need = min_price(r["fair"])
                ok = bool(price and price >= need)
                if ok:
                    why = (f"кэф {price:.2f} выше честного порога {need:.2f} — перевес "
                           f"{r['ev'] * 100:+.1f}% против оценки шанса")
                else:
                    gap = ((1 / price) - r["fair"]) * 100 if price else None
                    why = (f"кэф {price:.2f} ниже честного порога {need:.2f} — Пари занижает "
                           f"шанс на {gap:+.1f} п.п., перевеса нет" if price else
                           "цены Пари нет в снимке — сравнить не с чем")
                if age > 180:
                    why += f" · снимок {age} мин назад, цена могла уйти"
                return {"label": _sel_label(r["market"], r["side"], r["point"], home, away),
                        "price": price, "prob": r["fair"],
                        "by_price": round(1 / price, 3) if price else None,
                        "need": need, "ev": r["ev"],
                        "verdict": "можно" if ok else "не ставь",
                        "why": why, "shadow": shadow}

            # тень: value (лучший EV) и риск (лучший EV при шансе ≤ 55%) —
            # обе не совпадают с основным выбором
            shadows = []
            rest = [r for r in live if r is not main]
            by_ev = sorted(rest, key=lambda r: -r["ev"])
            if by_ev:
                shadows.append({**pack(by_ev[0]), "kind": "value"})
            risks = sorted((r for r in rest if r["fair"] <= 0.55), key=lambda r: -r["ev"])
            risk = next((r for r in risks if not by_ev or r is not by_ev[0]), None)
            if risk:
                shadows.append({**pack(risk), "kind": "risk"})

            out.append({"sport": sport, "home": home, "away": away, "start": start,
                        "age_min": age,
                        "fav": (home if fav_side == "home" else away) if fav_side else None,
                        "fav_price": ml[fav_side]["best"] if fav_side else None,
                        "main": pack(main),
                        "shadows": shadows})
    return out


def _premium(db_path) -> dict:
    """Премиум-контур: отдельный счёт, ноги от 80%, флэт 1% — «самое проходимое»."""
    from . import vbank
    db = vbank.connect(db_path)
    st = vbank.premium_state(db)
    settled = st["settled"]
    won = sum(1 for c in settled if (c["result"] or 0) >= 1)
    lost = sum(1 for c in settled if c["result"] == 0)
    staked = sum(c["stake"] for c in settled)
    pnl = sum((c["payout"] or 0) - c["stake"] for c in settled)
    hist = []
    for c in sorted(settled, key=lambda c: c["created_at"], reverse=True)[:10]:
        legs = [dict(r) for r in db.execute(
            "SELECT home, away, bet, price, prob FROM picks WHERE coupon_id=?", (c["id"],))]
        hist.append({"legs": legs, "price": c["price"], "stake": c["stake"],
                     "result": c["result"], "pnl": (c["payout"] or 0) - c["stake"]})
    return {"bank": st["bank"], "start": vbank.PREMIUM_START,
            "min_p": vbank.PREMIUM_MIN_P, "stake_rule": "¼ Келли · макс 5% банка",
            "settled": len(settled), "pending": len(st["pending"]),
            "w": won, "l": lost, "turnover": staked, "pnl": pnl,
            "roi": pnl / staked if staked else None, "history": hist}


def _markets_vb(db) -> dict:
    """Все время по рынкам и сторонам — закрытые ноги виртуальных билетов
    (песочница + банк). Одинары: P&L по stake ноги; экспрессы — отдельной
    строкой целиком (stake купона), чтобы не дробить между рынками."""
    from .picks import group_of
    legs = [dict(r) for r in db.execute(
        "SELECT p.*, c.stake AS c_stake, c.note AS c_kind FROM picks p "
        "JOIN coupons c ON c.id = p.coupon_id "
        "WHERE p.source IN ('sandbox','bank') AND c.note != 'premium' "
        "AND p.result IS NOT NULL AND p.price IS NOT NULL "
        "AND p.grp != ''").fetchall()]
    closed = [l for l in legs if l["result"] >= 0]     # −1 = не рассчитано → «аннулировано»
    agg: dict = {}

    def bucket(name, l, stake):
        a = agg.setdefault(name, {"w": 0, "l": 0, "p": 0, "ann": 0, "prices": [],
                                  "probs": [], "pnl": 0.0, "stake": 0.0})
        res = l["result"]
        if res < 0:
            a["ann"] += 1
            return
        a["w"] += res == 1
        a["l"] += res == 0
        a["p"] += res == 0.5
        a["prices"].append(l["price"])
        if l["prob"] is not None:
            a["probs"].append(l["prob"])
        if stake:
            a["pnl"] += stake * ((l["price"] - 1) if res == 1 else (0 if res == 0.5 else -1))
            a["stake"] += stake

    for l in legs:
        multi = l["c_kind"] in ("express",) or (
            l["c_stake"] is not None and l["stake"] is None)
        if multi:
            continue        # экспрессы — после циклом по купонам
        bucket(l["grp"], l, l["stake"] or 0)
    # экспрессы целиком, одной строкой «экспресс»
    exps = [dict(r) for r in db.execute(
        "SELECT p.*, c.stake AS c_stake FROM picks p JOIN coupons c ON c.id = p.coupon_id "
        "WHERE p.source IN ('sandbox','bank') AND c.note != 'premium' "
        "AND p.result IS NOT NULL AND p.grp != '' "
        "AND p.coupon_id IN (SELECT coupon_id FROM picks WHERE source IN ('sandbox','bank') "
        "GROUP BY coupon_id HAVING COUNT(*) > 1)").fetchall()]
    by_c: dict = {}
    for l in exps:
        by_c.setdefault(l["coupon_id"], []).append(l)
    for cid, ls in by_c.items():
        stake = ls[0]["c_stake"] or 0
        price = 1.0
        for l in ls:
            price *= l["price"]
        res = 0.0 if any(l["result"] == 0 for l in ls) else \
            (min(l["result"] for l in ls) if any(l["result"] < 1 for l in ls) else 1.0)
        pseudo = {"result": res, "price": round(price, 3),
                  "prob": None}
        bucket("экспресс", pseudo, stake if res >= 0 else 0)
    rows = []
    for name, a in agg.items():
        decided = a["w"] + a["l"]
        rows.append({"grp": name, "w": a["w"], "l": a["l"], "p": a["p"], "ann": a["ann"],
                     "hit": a["w"] / decided if decided else None,
                     "avg_price": sum(a["prices"]) / len(a["prices"]) if a["prices"] else None,
                     "avg_prob": sum(a["probs"]) / len(a["probs"]) if a["probs"] else None,
                     "pnl": a["pnl"], "stake": a["stake"]})
    rows.sort(key=lambda r: -r["pnl"])
    return {"closed": len(closed), "rows": rows}


def open_bets(db) -> List[dict]:
    """Открытые билеты (песочница + банк): ноги с кэфом и шансом."""
    rows = [dict(r) for r in db.execute(
        "SELECT p.sport, p.home, p.away, p.kickoff, p.bet, p.price, p.prob, p.stake, "
        "p.source, c.note AS kind FROM picks p JOIN coupons c ON c.id = p.coupon_id "
        "WHERE p.source IN ('sandbox','bank') AND c.note != 'premium' "
        "AND p.result IS NULL ORDER BY p.kickoff").fetchall()]
    return rows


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
    out["premium"] = _safe(lambda: _premium(path))
    out["my_sandbox"] = _safe(lambda: _my_sandbox(db))
    out["picks"] = _safe(lambda: _picks(db))
    out["markets"] = _safe(lambda: _markets(db))
    out["markets_vb"] = _safe(lambda: _markets_vb(db))
    out["open_bets"] = _safe(lambda: open_bets(db))
    out["selections"] = _safe(lambda: _selections(db))
    from . import pari_lag
    out["lag"] = _safe(lambda: pari_lag.find(db_path or journal.DEFAULT_DB))

    from . import sandbox
    out["lab"] = _safe(lambda: {"text": sandbox.lab_report(db)})

    from .cards import _blocked_segments
    out["blocked"] = _safe(_blocked_segments)
    out["roles"] = _safe(_roles)
    return out
