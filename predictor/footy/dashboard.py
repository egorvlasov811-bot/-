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


def _selections(db, rules=()) -> List[dict]:
    """Отобранные котировки: из последнего снимка каждого предстоящего матча
    основной выбор — самый вероятный исход (максимальный честный шанс);
    тень: value (лучший EV) и риск (лучший EV при шансе ≤55%).
    rules (model_audit.rules): гейт-ноги не показываются как value/риск,
    бейдж недооценённого бакета — серая строка, стейк не меняет."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    from . import model_audit as ma
    from .value import min_price
    out: List[dict] = []
    for sport, (s_t, l_t) in (("hockey", ("nhl_snapshots", "nhl_lines")),
                              ("basketball", ("nba_snapshots", "nba_lines"))):
        try:
            rows = [dict(r) for r in db.execute(
                f"SELECT l.game_id, l.market, l.side, l.point, l.fair, l.best, l.ru, "
                f"s.taken_at, s.start, s.home, s.away FROM {l_t} l JOIN {s_t} s "
                f"ON s.id = l.snapshot_id WHERE l.ru IS NOT NULL AND s.start > ? "
                f"AND s.id IN (SELECT MAX(id) FROM {s_t} GROUP BY game_id) "
                f"ORDER BY s.start", (now.isoformat(),))]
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
                        "why": why, "shadow": shadow,
                        "badge": ma.badge_for(rules, r["fair"])}

            # тень: value (лучший EV) и риск (лучший EV при шансе ≤ 55%) —
            # обе не совпадают с основным выбором
            shadows = []
            # гейт reliability: переоценённые бакеты не показываем как value/риск
            rest = [r for r in live if r is not main
                    and not ma.gate_for(rules, r["fair"])]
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


def _premium_board(db, rules=()) -> dict:
    """Три колонки дашборда: премиум-кандидат, превью ближайших окон, антилист.
    Только отображение: зеркалит фильтры premium_decide по vbank_cands
    (padj ≥ 80%, кэф ≥ PREMIUM_MIN_ODDS, цена не ниже честного порога,
    вратари подтверждены), ничего не ставит и не меняет контуры.
    rules — бейдж/гейт reliability."""
    import json
    from datetime import datetime, timedelta, timezone
    from . import model_audit as ma, roles, vbank
    from .value import min_price
    now = datetime.now(timezone.utc)
    empty = {"candidate": None, "windows": [], "anti": [], "sgp": []}
    try:
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM vbank_cands WHERE kickoff > ? AND price IS NOT NULL "
            "ORDER BY kickoff", (now.isoformat(),))]
    except Exception:
        return empty            # таблицы кандидатов нет — блок просто пуст
    if not rows:
        return empty
    cfg = roles.load()

    def anti_role(sport, team, venue):
        for slot, s in ((cfg.get(sport) or {}).get(team) or {}).items():
            v, role = slot.split("_")
            if v == venue:
                m = roles.role_mark(sport, team, v, role, cfg)
                if m and m["cls"] == "anti":
                    return slot
        return None

    def leg_team(r):
        if r["bet"].startswith(r["home"]):
            return r["home"], "home"
        if r["bet"].startswith(r["away"]):
            return r["away"], "away"
        return None, None

    def grp_label(bet, grp):
        # имя рынка для отображения — из текста ставки: picks.group_of путает
        # «Победа» с btts (подстрока «обе»), в антилист это тащить нельзя
        t = bet.lower()
        if "победа" in t:
            return "h2h"
        if "не проиграет" in t:
            return "dc"
        if "итб" in t or "итм" in t:
            return "team"
        if "фора" in t:
            return "spread"
        if "тб" in t or "тм" in t:
            return "totals"
        return grp

    # одна строка на (матч, ставка): основная цена — Пари/Фонбет (src='ru'),
    # src='best' — только справка best_price; без ru нога не премиум
    best: dict = {}
    ref_best: dict = {}
    for r in rows:
        k = (r["home"], r["away"], r["bet"])
        tgt = best if r["src"] == "ru" else ref_best
        if k not in tgt or (r["price"] or 0) > (tgt[k]["price"] or 0):
            tgt[k] = r
    matches: dict = {}
    ot_cache: dict = {}
    ot_now = vbank._now()
    for k in list(best) + [k for k in ref_best if k not in best]:
        r = best.get(k) or ref_best[k]
        has_ru = k in best
        m = matches.setdefault((r["home"], r["away"], r["kickoff"]),
                               {"home": r["home"], "away": r["away"], "start": r["kickoff"],
                                "sport": r["sport"], "legs": [], "anti": []})
        p, price = r["padj"] or 0.0, r["price"]
        ot_factor = vbank._ot_correct(db, dict(r), ot_now, ot_cache)
        p *= ot_factor                      # зеркало коррекции decide/premium
        need = min_price(p)
        ref = json.loads(r["ref"] or "{}")
        gk_ok = r["sport"] != "hockey" or bool(ref.get("conf"))
        gate = ma.gate_for(rules, p)
        period = vbank.is_period_market(ref.get("market", ""), r["bet"], ref.get("key"))
        cm, cs, _cp = vbank._cand_key(dict(r))
        in_cor = vbank.check_price_corridor(cm, cs, price, db)
        premium = (has_ru and not period and p >= vbank.PREMIUM_MIN_P and price >= need
                   and price >= vbank.PREMIUM_MIN_ODDS and gk_ok and not gate
                   and in_cor)
        from .preliminary_picks import parse_home_away
        tt, tside = parse_home_away(r["bet"], r["home"], r["away"])
        m["legs"].append({"bet": r["bet"], "price": price, "prob": p, "grp": r["grp"],
                          "premium": premium, "need": need, "src": r["src"],
                          "best_price": ref_best[k]["price"] if k in ref_best else None,
                          "is_team_total": tt, "team_side": tside,
                          "is_period_market": period,
                          "ot_correction_applied": ot_factor < 1.0,
                          "ot_correction_factor": ot_factor,
                          "price_in_corridor": in_cor,
                          "corridor_min": vbank.corridor_bounds(cm, cs, db)[0],
                          "corridor_max": vbank.corridor_bounds(cm, cs, db)[1],
                          "badge": ma.badge_for(rules, p)})
        mm = f"{r['home']}–{r['away']}"
        if period:
            m["anti"].append(f"{mm}: периодный рынок — не для премиума "
                             f"до калибровки модели ({r['bet']})")
        elif gate:
            m["anti"].append(f"{mm}: переоценка модели (бакет {gate['bucket']}, "
                             f"Δ{gate['delta_pp']:+.1f}, песочница n={gate['n']}) "
                             f"— не для банка ({r['bet']})")
        elif p < vbank.PREMIUM_MIN_P:
            m["anti"].append(f"{mm}: модель {p * 100:.0f}% вне коридора "
                             f"{vbank.PREMIUM_MIN_P * 100:.0f}–{vbank.P_HI * 100:.0f}% ({r['bet']})")
        elif not has_ru:
            m["anti"].append(f"{mm}: нет цены Пари (только лучшая {price:.2f}) "
                             f"— не для премиума ({r['bet']})")
        elif price < need:
            m["anti"].append(f"{mm}: цена {price:.2f} вне коридора от {need:.2f} "
                             f"для {grp_label(r['bet'], r['grp'])} ({r['bet']})")
        elif price < vbank.PREMIUM_MIN_ODDS:
            m["anti"].append(f"{mm}: кэф {price:.2f} < {vbank.PREMIUM_MIN_ODDS:.2f} "
                             f"— микро-кэф не для премиума ({r['bet']})")
        elif not gk_ok:
            m["anti"].append(f"{mm}: вратари не подтверждены ({r['bet']})")
        team, venue = leg_team(r)
        if team:
            sport_key = {"hockey": "nhl", "basketball": "nba"}.get(r["sport"], r["sport"])
            slot = anti_role(sport_key, team, venue)
            if slot:
                m["anti"].append(f"{mm}: {r['bet']} — стоп-команда {team} ({slot})")

    def combo(m, team):
        """🔗-строка одного матча: «не проиграет» + ИТБ той же команды (SGP,
        только отображение; совместную вероятность не считаем)."""
        if not team:
            return None
        dc = next((l for l in m["legs"] if team in l["bet"] and "не проиграет" in l["bet"]), None)
        itb = next((l for l in m["legs"] if l["bet"].startswith(team) and "ИТБ" in l["bet"]), None)
        if not dc or not itb:
            return None
        strip = lambda s: s.replace(" (осн. время)", "")
        return f"{strip(dc['bet'])} + {strip(itb['bet'])}"

    windows = []
    for m in sorted(matches.values(), key=lambda m: m["start"])[:6]:
        st = datetime.fromisoformat(m["start"].replace("Z", "+00:00"))
        if st > now + timedelta(hours=36):
            continue
        legs = sorted(m["legs"], key=lambda l: -l["prob"])[:3]
        from . import stake
        smode = stake.mode(db)
        for l in legs:
            l["stake_rec"] = stake.recommend(l["prob"], l["price"], mode=smode,
                                             db=db, now=now)
        top = next((l for l in legs if l["premium"]), legs[0])
        team, _ = leg_team({"bet": top["bet"], "home": m["home"], "away": m["away"]})
        # отдельная группа: same-game пара премиум-ног с записанным joint
        sgp = None
        prem = sorted((l for l in m["legs"] if l["premium"]), key=lambda l: -l["prob"])[:2]
        if len(prem) == 2:
            jp = vbank._joint_prob(db, m["start"][:10], m["home"], m["away"],
                                   prem[0]["bet"], prem[1]["bet"])
            if jp:
                odds = round(prem[0]["price"] * prem[1]["price"], 3)
                sgp = {"legs": prem, "joint": jp, "odds": odds, "ev": jp * odds - 1}
        from . import extra_markets
        windows.append({"home": m["home"], "away": m["away"], "start": m["start"],
                        "sport": m["sport"],
                        "window_open": (st - timedelta(minutes=vbank.PREMIUM_T[1])).isoformat(),
                        "legs": legs, "combo": combo(m, team), "sgp": sgp,
                        "extra": extra_markets.for_match(db, m["home"], m["away"])})
    cand = next((w for w in windows if any(l["premium"] for l in w["legs"])), None)
    candidate = None
    if cand:
        leg = max((l for l in cand["legs"] if l["premium"]), key=lambda l: l["prob"])
        candidate = {**cand, "leg": leg}
    anti = []
    for m in sorted(matches.values(), key=lambda m: m["start"])[:6]:
        for a in m["anti"]:
            if a not in anti:
                anti.append(a)
    return {"candidate": candidate, "windows": windows, "anti": anti[:15],
            "sgp": [{"home": w["home"], "away": w["away"], "start": w["start"], **w["sgp"]}
                    for w in windows if w["sgp"]]}


def _premium(db_path) -> dict:
    """Премиум-контур: отдельный счёт, ноги от 80%, сумма — ¼ Келли."""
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
                     "result": c["result"], "pnl": (c["payout"] or 0) - c["stake"],
                     "kind": c["note"]})
    return {"bank": st["bank"], "start": vbank.PREMIUM_START,
            "min_p": vbank.PREMIUM_MIN_P, "min_odds": vbank.PREMIUM_MIN_ODDS,
            "stake_rule": "¼ Келли · макс 5% банка",
            "settled": len(settled), "pending": len(st["pending"]),
            "sgp_n": sum(1 for c in st["settled"] + st["pending"]
                         if c["note"] == "premium_sgp"),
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
        "WHERE p.source IN ('sandbox','bank') AND c.note NOT IN ('premium','premium_sgp') "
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
        multi = l["c_kind"] in ("express", "sgp") or (
            l["c_stake"] is not None and l["stake"] is None)
        if multi:
            continue        # экспрессы — после циклом по купонам
        bucket(l["grp"], l, l["stake"] or 0)
    # экспрессы целиком, одной строкой «экспресс»
    exps = [dict(r) for r in db.execute(
        "SELECT p.*, c.stake AS c_stake, c.note AS c_kind FROM picks p "
        "JOIN coupons c ON c.id = p.coupon_id "
        "WHERE p.source IN ('sandbox','bank') AND c.note NOT IN ('premium','premium_sgp') "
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
        name = "same-game (joint)" if ls[0].get("c_kind") == "sgp" else "экспресс"
        bucket(name, pseudo, stake if res >= 0 else 0)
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
        "WHERE p.source IN ('sandbox','bank') AND c.note NOT IN ('premium','premium_sgp') "
        "AND p.result IS NULL ORDER BY p.kickoff").fetchall()]
    return rows


def picks_history(db_path: Optional[str] = None, days: int = 30,
                  sport: Optional[str] = None, status: Optional[str] = None,
                  limit: int = 20) -> dict:
    """Журнал советов для дашборда: последние советы из picks + реальные
    ставки из real_bets. Фильтры: период (дни), спорт (nhl/nba/football),
    статус (all/won/lost). Сводка считается по всему отфильтрованному
    периоду, таблица — последние `limit` записей. ROI — в единицах ставки
    (кэф−1 при выигрыше, −1 при проигрыше), одинаково для обоих источников."""
    from datetime import datetime, timedelta, timezone
    from . import picks as pk
    if days <= 0:
        raise ValueError("days должен быть > 0")
    sport = (sport or "").lower() or None
    if sport not in (None, "nhl", "nba", "football"):
        raise ValueError(f"неизвестный спорт: {sport}")
    status = (status or "all").lower()
    if status not in ("all", "won", "lost"):
        raise ValueError(f"неизвестный статус: {status}")
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    db = pk.connect(db_path)
    sport_map = {"hockey": "nhl", "basketball": "nba", "football": "football"}
    rows: List[dict] = []

    for r in db.execute("SELECT * FROM picks WHERE created_at >= ? "
                        "ORDER BY created_at DESC", (since,)):
        sp = sport_map.get(r["sport"] or "football", r["sport"])
        if sport and sp != sport:
            continue
        res = r["result"]
        state = ("pending" if res is None else "won" if res == 1 else
                 "lost" if res == 0 else "void" if res == 0.5 else "ann")
        if status == "won" and state != "won":
            continue
        if status == "lost" and state != "lost":
            continue
        stake, price = r["stake"], r["price"]
        pnl = None
        unit = "₽" if stake else "ед."
        if state in ("won", "lost", "void") and price:
            base = stake or 1.0
            pnl = round(base * ((price - 1) if state == "won" else
                                0 if state == "void" else -1), 2)
        clv = (round(price / r["close_price"] - 1, 4)
               if price and r["close_price"] else None)
        rows.append({"date": r["created_at"], "sport": sp,
                     "match": f"{r['home']} — {r['away']}", "bet": r["bet"],
                     "odds": price, "prob": r["prob"], "result": state,
                     "pnl": pnl, "pnl_unit": unit, "clv": clv,
                     "source": r["source"]})

    from . import real_bets as rb
    try:
        db.executescript(rb.SCHEMA)
        rb._migrate_origin(db)
        real = db.execute("SELECT * FROM real_bets WHERE date >= ? "
                          "AND origin != 'shadow' ORDER BY date DESC",
                          (since[:10],)).fetchall()
    except Exception:
        real = []                     # таблицы real_bets нет — блок только из picks
    for r in real:
        sp = (r["sport"] or "").lower()
        sp = {"hockey": "nhl", "basketball": "nba"}.get(sp, sp)
        if sport and sp != sport:
            continue
        state = {"won": "won", "lost": "lost", "void": "void"}.get(
            r["actual_result"], "pending")
        if status == "won" and state != "won":
            continue
        if status == "lost" and state != "lost":
            continue
        try:
            home, away = rb._split_match(r["match"])
            bet = _sel_label(r["market"], r["side"], r["point"] or "", home, away)
        except Exception:
            bet = f"{r['market']} {r['side']} {r['point'] or ''}".strip()
        rows.append({"date": r["date"], "sport": sp, "match": r["match"],
                     "bet": bet, "odds": r["odds"], "prob": r["fair_prob"],
                     "result": state,
                     "pnl": round(r["pnl"] * 100, 2) if r["pnl"] is not None else None,
                     "pnl_unit": "% банка", "clv": r["clv"], "source": "real"})

    rows.sort(key=lambda r: r["date"] or "", reverse=True)
    settled = [r for r in rows if r["result"] in ("won", "lost")]
    won = sum(1 for r in settled if r["result"] == "won")
    with_odds = [r for r in settled if r["odds"]]
    roi = (sum((r["odds"] - 1) if r["result"] == "won" else -1
               for r in with_odds) / len(with_odds)) if with_odds else None
    clvs = [r["clv"] for r in rows if r["clv"] is not None]
    summary = {"n": len(rows), "won": won, "lost": len(settled) - won,
               "pending": sum(1 for r in rows if r["result"] == "pending"),
               "void": sum(1 for r in rows if r["result"] == "void"),
               "winrate": won / len(settled) if settled else None,
               "roi": roi,
               "avg_odds": (sum(r["odds"] for r in with_odds) / len(with_odds))
               if with_odds else None,
               "avg_clv": sum(clvs) / len(clvs) if clvs else None,
               "clv_n": len(clvs)}
    return {"rows": rows[:limit], "summary": summary,
            "days": days, "sport": sport, "status": status}


def collect(db_path: Optional[str] = None) -> dict:
    from . import journal
    path = db_path or journal.DEFAULT_DB
    db = journal.connect(path)
    out = {"db": path}

    from . import journal as fj
    from . import calibration
    out["football"] = _safe(lambda: fj.report(db))
    out["calibration"] = _safe(lambda: fj.calibration(db))
    out["blend_calibration"] = _safe(lambda: calibration.blend_board(db))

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
    from . import exposure
    out["exposure"] = _safe(lambda: exposure.report(db))
    from . import mc_sim
    out["mc"] = _safe(lambda: mc_sim.summary(db))
    from . import vbank as vb_mod
    out["paper_bank"] = _safe(lambda: vb_mod.paper_sim(db))
    from . import labels
    out["market_ru"] = labels.MARKET_RU   # единый словарь рынков (отображение)
    from . import model_audit
    out["inputs"] = _safe(lambda: model_audit.inputs(db))
    out["model_audit"] = _safe(lambda: model_audit.audit(db))
    rules = _safe(lambda: model_audit.rules(db)) or []
    out["reliability_rules"] = rules
    out["open_bets"] = _safe(lambda: open_bets(db))
    out["selections"] = _safe(lambda: _selections(db, rules))
    out["premium_board"] = _safe(lambda: _premium_board(db, rules))

    def _gated_values():
        from . import value_bets as vb
        gated = vb.apply_card_filter(db, vb.find(db, limit=10))[2]
        return [{**r, "label": _sel_label(r["market"], r["side"], r["point"],
                                         r["home"], r["away"])} for r in gated]
    out["gated"] = _safe(_gated_values)
    from . import real_bets
    out["clv"] = _safe(lambda: real_bets.clv_metrics(db))
    out["shadow"] = _safe(lambda: real_bets.shadow_report(db, days=7))
    from . import settle_loop
    out["daily_report"] = _safe(lambda: settle_loop.morning_report(db))
    from . import pari_lag
    out["lag"] = _safe(lambda: pari_lag.find(db_path or journal.DEFAULT_DB))
    out["lag_started"] = _safe(lambda: pari_lag.started(db_path or journal.DEFAULT_DB))

    from . import sandbox
    out["lab"] = _safe(lambda: {"text": sandbox.lab_report(db)})

    from .cards import _blocked_segments
    out["blocked"] = _safe(_blocked_segments)
    out["roles"] = _safe(_roles)
    return out
