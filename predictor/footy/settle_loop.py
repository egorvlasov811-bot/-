"""Замкнутый цикл «сигнал → ставка → результат → отчёт».

evening_settle — вечерний прогон (launchd ai.footy.evening-settle, 02:00 МСК):
  * picks.grade (бесплатные ESPN/NHL/football-data) рассчитывает советы и купоны;
  * реальные ставки real_bets за день закрываются по счёту из nhl_results /
    nba_results (авто-закрытие Pinnacle и CLV — внутри real_bets.settle_bet);
  * советы, оставшиеся без результата после сыгранного матча, помечаются
    needs_manual в betting_journal (футбол и всё, что API не нашёл);
  * daily_risk_log обновляется через advice_journal.daily_pnl.

morning_report — отчёт за вчера для утренней рассылки и дашборда:
  всего/зашло/winrate/средний CLV, топ-3 промаха и топ-3 захода с разбором
  (шанс модели против рыночного 1/кэф, EV). Только чтение результатов.

CLI: python -m footy evening-settle [--date YYYY-MM-DD]
     python -m footy morning-report [--date YYYY-MM-DD] [--json]
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

MSK = timezone(timedelta(hours=3))
LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "evening_settle.log")

logger = logging.getLogger("settle_loop")


def _log() -> None:
    if not logger.handlers:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        h = logging.FileHandler(LOG, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(h)
        logger.setLevel(logging.INFO)


def _target_day(date: Optional[str], now: datetime) -> str:
    if date:
        try:
            return datetime.strptime(date, "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise ValueError(f"дата должна быть YYYY-MM-DD: {date}")
    return (now.astimezone(MSK) - timedelta(days=1)).date().isoformat()


def _real_result(db, row) -> Optional[str]:
    """Исход реальной ставки по финальному счёту из журналов НХЛ/НБА.
    None — счёт неизвестен или спорт не поддерживается (футбол вручную)."""
    from . import teams, real_bets as rb
    from . import hockey_journal as hj, basketball_journal as bj
    home, away = rb._split_match(row["match"])
    if not home or not away:
        return None
    sport = (row["sport"] or "").upper()
    if sport not in ("NHL", "NBA"):
        return None
    s_t, r_t = (("nhl_snapshots", "nhl_results") if sport == "NHL"
                else ("nba_snapshots", "nba_results"))
    try:
        games = db.execute(f"SELECT game_id, home, away FROM {s_t} "
                           "GROUP BY game_id").fetchall()
        g = teams.match_pair(home, away, {(x["home"], x["away"]): x for x in games})
        if g is None:
            return None
        r = db.execute(f"SELECT * FROM {r_t} WHERE game_id=?",
                       (g["game_id"],)).fetchone()
    except Exception:
        return None
    if r is None:
        return None
    r = dict(r)
    market = (row["market"] or "").lower()
    side = (row["side"] or "").lower()
    if market in ("ml", "moneyline") and side not in ("home", "away"):
        side = "home" if teams.best_match(side, [g["home"]]) else \
            "away" if teams.best_match(side, [g["away"]]) else None
        if not side:
            return None
    if sport == "NHL":
        o = hj.outcome(market, side, row["point"] or "", r["hg"], r["ag"],
                       r.get("last_period"),
                       periods=(r.get("p1"), r.get("p2"), r.get("p3")))
    else:
        o = bj.outcome(market, side, row["point"] or "", r["hs"], r["as_"])
    return {1: "won", 0: "void", -1: "lost"}.get(o)


def _refresh_results(db) -> None:
    """Свежие счёты в nhl_results/nba_results перед закрытием реальных ставок:
    settle не должен зависеть от того, отработали ли digest/bot/CLI.
    Бесплатные API (NHL сводки/ESPN), сбой не ломает settle."""
    from . import hockey_journal as hj, basketball_journal as bj
    from .data.nhl import NhlData
    from .basketball_service import BasketballService
    try:
        hj.update_results(db, NhlData())
    except Exception as e:
        print(f"settle NHL results: {e}")
    try:
        bj.update_results(db, BasketballService().data)
    except Exception as e:
        print(f"settle NBA results: {e}")


def evening_settle(db, date: Optional[str] = None,
                   now: Optional[datetime] = None) -> dict:
    """Вечерний settle-прогон за день (деф. вчерашний по МСК). Идемпотентен."""
    from . import picks, advice_journal as aj, real_bets as rb
    _log()
    db.executescript(rb.SCHEMA)      # origin-колонка shadow нужна всем запросам ниже
    rb._migrate_origin(db)
    now = now or datetime.now(timezone.utc)
    day = _target_day(date, now)
    graded = picks.grade(db, now=now)      # бесплатные API + advice_journal.sync
    _refresh_results(db)

    settled_real = []
    try:
        open_real = db.execute("SELECT * FROM real_bets WHERE actual_result='open' "
                               "AND date <= ?", (day,)).fetchall()
    except Exception:
        open_real = []                     # таблицы real_bets нет
    for r in open_real:
        res = _real_result(db, r)
        if res is None:
            continue
        row = rb.settle_bet(db, r["id"], res, now=now)
        settled_real.append({"id": r["id"], "result": res,
                             "clv": row["clv"] if row else None})

    # советы без результата после сыгранного матча → ручной расчёт
    manual = []
    for t in db.execute("SELECT * FROM betting_journal WHERE kind='tip' "
                        "AND result IS NULL").fetchall():
        ko = t["kickoff"] or ""
        try:
            start = datetime.fromisoformat(ko.replace("Z", "+00:00")) if len(ko) > 10 \
                else datetime.fromisoformat(ko[:10] + "T23:59:00+00:00")
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if now < start + timedelta(hours=picks.GRADE_AFTER_H):
            continue
        db.execute("UPDATE betting_journal SET status='needs_manual', "
                   "note=COALESCE(NULLIF(note,''), 'авто-settle: результат не найден') "
                   "WHERE id=?", (t["id"],))
        manual.append({"id": t["id"], "match": f"{t['home']} — {t['away']}",
                       "bet": t["bet"], "sport": t["sport"]})
    db.commit()

    aj.daily_pnl(db, days=7, now=now)      # дневной реестр → daily_risk_log
    recalibrated = []
    try:   # накопилось ≥50 новых рассчитанных ставок → перекалибровка модели
        from . import calibration
        recalibrated = [r["sport"] for r in calibration.maybe_recalibrate(db, now=now)
                        if r["fitted"]]
    except Exception as e:
        logger.error("calibration: %s", e)
    blend_updates = []
    try:   # адаптивный blend по rolling CLV (последние BLEND_WINDOW ставок)
        from . import calibration
        for sp in ("NHL", "NBA", "FOOTBALL"):
            clvs = [r["clv"] for r in db.execute(
                "SELECT clv FROM real_bets WHERE sport=? AND "
                "actual_result IN ('won','lost') AND clv IS NOT NULL "
                "AND origin != 'shadow' "
                "ORDER BY date DESC, id DESC LIMIT ?", (sp, calibration.BLEND_WINDOW))]
            rep = calibration.update_calibration(sp, clvs, db=db, now=now)
            blend_updates.append(rep)
            if rep["updated"]:
                logger.info("Calibration update: %s blend %.2f→%.2f "
                            "(CLV mean %+.1f%%, n=%s)",
                            sp, rep["old"], rep["new"], rep["clv_mean"] * 100, rep["n"])
            else:
                logger.info("Calibration: %s blend без изменений (%s)",
                            sp, rep["reason"])
    except Exception as e:
        logger.error("blend calibration: %s", e)
    try:   # разрез home/away по ИТБ — для пересмотра после 10+ ставок с CLV
        _record_team_totals(db)
    except Exception as e:
        logger.error("team totals: %s", e)
    still_open = db.execute("SELECT COUNT(*) FROM betting_journal WHERE kind='tip' "
                            "AND result IS NULL").fetchone()[0]
    out = {"date": day, "graded": graded, "real_settled": settled_real,
           "needs_manual": manual, "still_open": still_open,
           "recalibrated": recalibrated, "blend_updates": blend_updates}
    logger.info("%s: grade=%s, real=%s, needs_manual=%s, open=%s, recalibrated=%s",
                day, graded, len(settled_real), len(manual), still_open, recalibrated)
    return out


TEAM_TOTAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS team_total_bets (
  source TEXT, ref_id INTEGER, day TEXT, sport TEXT, home TEXT, away TEXT,
  bet TEXT, is_team_total INTEGER, team_side TEXT, result TEXT, clv REAL,
  PRIMARY KEY (source, ref_id)
);
"""


def _record_team_totals(db) -> int:
    """Разрез home/away рассчитанных ИТБ (picks + real_bets market='team')
    в team_total_bets — аналитика для пересмотра после 10+ ставок с CLV.
    Shadow: на отбор не влияет. Идемпотентно (upsert по source+ref_id)."""
    from .preliminary_picks import parse_home_away
    db.executescript(TEAM_TOTAL_SCHEMA)
    n = 0
    for r in db.execute("SELECT id, created_at, sport, home, away, bet, result, price, "
                        "close_price, kickoff FROM picks WHERE result IN (0,1) AND "
                        "(bet LIKE '%ИТБ%' OR bet LIKE '%ИТМ%')"):
        tt, side = parse_home_away(r["bet"], r["home"], r["away"])
        clv = (r["price"] / r["close_price"] - 1) \
            if r["price"] and r["close_price"] else None
        day = (r["kickoff"] or r["created_at"] or "")[:10]
        db.execute("INSERT INTO team_total_bets (source, ref_id, day, sport, home, away, "
                   "bet, is_team_total, team_side, result, clv) "
                   "VALUES ('picks',?,?,?,?,?,?,?,?,?,?) "
                   "ON CONFLICT(source, ref_id) DO UPDATE SET result=excluded.result, "
                   "clv=excluded.clv, team_side=excluded.team_side",
                   (r["id"], day, r["sport"], r["home"], r["away"], r["bet"],
                    1 if tt else 0, side, "won" if r["result"] == 1 else "lost", clv))
        n += 1
    try:
        rows = db.execute("SELECT id, date, sport, match, market, side, point, "
                          "actual_result, clv FROM real_bets WHERE market='team' "
                          "AND actual_result IN ('won','lost')").fetchall()
    except Exception:
        rows = []
    for r in rows:
        home, _, away = (r["match"] or "").partition(" vs ")
        side = "home" if (r["side"] or "").startswith("home") else "away"
        db.execute("INSERT INTO team_total_bets (source, ref_id, day, sport, home, away, "
                   "bet, is_team_total, team_side, result, clv) "
                   "VALUES ('real',?,?,?,?,?,?,1,?,?,?) "
                   "ON CONFLICT(source, ref_id) DO UPDATE SET result=excluded.result, "
                   "clv=excluded.clv",
                   (r["id"], r["date"], r["sport"], home, away,
                    f"{r['match']} · {r['market']} {r['side']} {r['point']}",
                    side, r["actual_result"], r["clv"]))
        n += 1
    db.commit()
    return n


def _nhl_pick_outcome(p, r, reg) -> Optional[int]:
    """Исход совета NHL: reg-рынки по СУММЕ ПЕРИОДОВ (осн. время), если она
    известна; иначе эвристика hj.outcome (минус гол ОТ/буллитов). Остальные
    рынки — как у контор (с ОТ), периодные — по голам периодов."""
    from . import hockey_journal as hj
    market, side, point = p["market"], p["side"], p["point"] or ""
    if reg and market in ("reg1x2", "regdc", "regtot", "regsp", "team"):
        hg, ag = reg
        sgn = lambda x: (x > 0) - (x < 0)
        if market == "reg1x2":
            return 1 if {"home": 1, "draw": 0, "away": -1}[side] == sgn(hg - ag) else -1
        if market == "regdc":
            return 1 if {"1X": hg >= ag, "X2": ag >= hg, "12": hg != ag}[side] else -1
        x = float(point)
        if market == "regtot":
            return sgn(hg + ag - x) * (1 if side == "over" else -1)
        if market == "regsp":
            return sgn((hg - ag if side == "home" else ag - hg) + x)
        team, ou = side.split("_")
        return sgn((hg if team == "home" else ag) - x) * (1 if ou == "over" else -1)
    return hj.outcome(market, side, point, r["hg"], r["ag"], r.get("last_period"),
                      periods=(r.get("p1"), r.get("p2"), r.get("p3")),
                      team_periods=(r.get("hp1"), r.get("ap1"), r.get("hp2"),
                                    r.get("ap2"), r.get("hp3"), r.get("ap3")))


def grade_picks_by_confidence(db, day: str, sport: str) -> List[dict]:
    """Грейдинг ВСЕХ советов модели из {sport}_picks за день по категориям
    confidence: n/won/winrate/avg_ev/avg_clv. Аналитика (stake=0), не банк.
    Нога берётся из последнего снимка дня по (game_id, market, side, point);
    без результата — пропускается. NHL: osn. время = hp1+hp2+hp3 vs ap1+…;
    закрытие — последний предматчевый fair из *_lines. NBA: счёт с ОТ,
    закрытие — close_* из nba_results."""
    from . import hockey_journal as hj, basketball_journal as bj
    s_t, p_t, r_t = (("nhl_snapshots", "nhl_picks", "nhl_results") if sport == "nhl"
                     else ("nba_snapshots", "nba_picks", "nba_results"))
    try:
        rows = db.execute(
            f"SELECT p.*, s.start, s.taken_at FROM {p_t} p "
            f"JOIN {s_t} s ON s.id = p.snapshot_id "
            f"WHERE substr(s.start,1,10)=? AND p.snapshot_id = ("
            f"SELECT MAX(p2.snapshot_id) FROM {p_t} p2 JOIN {s_t} s2 ON s2.id=p2.snapshot_id "
            f"WHERE p2.game_id=p.game_id AND p2.market=p.market AND p2.side=p.side "
            f"AND p2.point=p.point AND substr(s2.start,1,10)=?)", (day, day)).fetchall()
    except Exception:
        return []
    groups: Dict[str, dict] = {}
    for p in rows:
        r = db.execute(f"SELECT * FROM {r_t} WHERE game_id=?", (p["game_id"],)).fetchone()
        if r is None:
            continue
        r = dict(r)
        closing = None
        if sport == "nhl":
            hp = [r.get(k) for k in ("hp1", "hp2", "hp3")]
            ap = [r.get(k) for k in ("ap1", "ap2", "ap3")]
            reg = (sum(hp), sum(ap)) if all(x is not None for x in hp + ap) else None
            o = _nhl_pick_outcome(p, r, reg)
            cf = hj._closing(db, p["game_id"], p["start"], p["taken_at"],
                             (p["market"], p["side"], p["point"]))
            closing = 1.0 / cf if cf else None
        else:
            o = bj.outcome(p["market"], p["side"], p["point"] or "", r["hs"], r["as_"])
            if p["market"] == "ml":
                closing = r.get("close_ml_h" if p["side"] == "home" else "close_ml_a")
            elif p["market"] == "spreads":
                closing = r.get("close_spread")
            elif p["market"] == "totals":
                closing = r.get("close_total")
        if o is None or not p["price"]:
            continue
        g = groups.setdefault(p["confidence"] or "—",
                              {"n": 0, "won": 0, "lost": 0, "void": 0,
                               "ev": [], "clv": []})
        g["n"] += 1
        g[{1: "won", 0: "void", -1: "lost"}[o]] += 1
        if p["ev"] is not None:
            g["ev"].append(p["ev"])
        if closing and closing > 1.0:
            g["clv"].append(p["price"] / closing - 1.0)
    out = []
    for conf, g in sorted(groups.items(), key=lambda kv: -kv[1]["n"]):
        dec = g["won"] + g["lost"]
        out.append({"confidence": conf, "n": g["n"], "won": g["won"],
                    "lost": g["lost"], "void": g["void"],
                    "winrate": (g["won"] / dec) if dec else None,
                    "avg_ev": (sum(g["ev"]) / len(g["ev"])) if g["ev"] else None,
                    "avg_clv": (sum(g["clv"]) / len(g["clv"])) if g["clv"] else None,
                    "clv_n": len(g["clv"])})
    return out


def _esc(s: str) -> str:
    return str(s).replace("*", "\\*").replace("_", "\\_").replace("`", "\\`")


def _analysis(t: dict) -> dict:
    """Детерминированный разбор: шанс модели против рыночного (1/кэф), EV."""
    prob, price = t.get("prob"), t.get("price")
    implied = round(1 / price, 4) if price else None
    ev = round(prob * price - 1, 4) if prob is not None and price else None
    return {"prob": prob, "implied": implied, "ev": ev,
            "diff_pp": round((prob - implied) * 100, 1)
            if prob is not None and implied is not None else None}


def morning_report(db, date: Optional[str] = None,
                   now: Optional[datetime] = None) -> dict:
    """Отчёт за день (деф. вчерашний по МСК): советы betting_journal +
    реальные ставки. Ничего не рассчитывает — только читает результаты."""
    from . import advice_journal as aj
    now = now or datetime.now(timezone.utc)
    day = _target_day(date, now)
    aj.sync(db, now)
    tips = [dict(r) for r in db.execute(
        "SELECT * FROM betting_journal WHERE kind='tip' "
        "AND substr(event_date,1,10)=? ORDER BY id", (day,))]
    close = {r["id"]: r["close_price"] for r in db.execute(
        "SELECT id, close_price FROM picks WHERE close_price IS NOT NULL")}
    clvs = []
    for t in tips:
        cp = close.get(t["ref_id"])
        t["clv"] = round(t["price"] / cp - 1, 4) if t["price"] and cp else None
        if t["clv"] is not None:
            clvs.append(t["clv"])
        t.update(_analysis(t))
    won = [t for t in tips if t["result"] == 1]
    lost = [t for t in tips if t["result"] == 0]
    void = [t for t in tips if t["result"] == 0.5]
    pending = [t for t in tips if t["result"] is None or t["result"] < 0]
    decided = len(won) + len(lost)
    profit = round(sum(t["profit"] or 0.0 for t in tips
                       if t["result"] in (0, 0.5, 1)), 2)

    try:   # origin-колонка могла отсутствовать в старой БД
        from . import real_bets as rb0
        db.executescript(rb0.SCHEMA)
        rb0._migrate_origin(db)
    except Exception:
        pass
    real = []
    try:
        for r in db.execute("SELECT * FROM real_bets WHERE date=? "
                            "AND actual_result != 'open' AND origin != 'shadow'",
                            (day,)):
            real.append(dict(r))
            if r["clv"] is not None:
                clvs.append(r["clv"])
    except Exception:
        pass
    shadow = None
    try:   # 👁️ shadow-советы за день: winrate/CLV без P&L (stake=0)
        from . import real_bets as rb
        shadow = rb.shadow_report(db, date=day, now=now)
    except Exception:
        pass
    conf_grades = {}
    try:   # 👁️ все советы дня по категориям confidence (аналитика, не банк)
        for sp in ("nhl", "nba"):
            conf_grades[sp] = grade_picks_by_confidence(db, day, sp)
    except Exception:
        pass

    top_missed = sorted(lost, key=lambda t: -(t["prob"] or 0))[:3]
    top_won = sorted(won, key=lambda t: -(t["ev"] if t["ev"] is not None else -9))[:3]
    lag, lag_started = [], []
    try:
        from . import pari_lag
        path = db.execute("PRAGMA database_list").fetchone()[2]
        lag = pari_lag.find(path)[:5]
        lag_started = pari_lag.started(path)[:5]
    except Exception:
        pass
    blend = []
    try:
        from . import calibration
        blend = calibration.blend_board(db)
    except Exception:
        pass
    return {"date": day, "lag": lag, "lag_started": lag_started, "blend": blend,
            "shadow": shadow, "conf_grades": conf_grades,
            "summary": {"n": len(tips), "won": len(won), "lost": len(lost),
                        "void": len(void), "pending": len(pending),
                        "winrate": len(won) / decided if decided else None,
                        "profit": profit,
                        "avg_clv": sum(clvs) / len(clvs) if clvs else None,
                        "clv_n": len(clvs),
                        "needs_manual": sum(1 for t in tips
                                            if t["status"] == "needs_manual")},
            "top_missed": top_missed, "top_won": top_won, "real": real}


def render_report(rep: dict) -> str:
    """Текст отчёта для Telegram (Markdown) и дашборда."""
    s = rep["summary"]
    pct = lambda x: "—" if x is None else f"{x * 100:.1f}%"
    lines = [f"📊 *Вчерашний отчёт — {rep['date']}*",
             f"Советов: {s['n']} · зашло {s['won']} (winrate {pct(s['winrate'])}) · "
             f"P&L {s['profit']:+.2f} ед."]
    if s["avg_clv"] is not None:
        lines.append(f"Средний CLV: {s['avg_clv'] * 100:+.2f}% (n={s['clv_n']})")
    for b in rep.get("blend") or []:
        clv_s = f"CLV {b['clv_mean'] * 100:+.1f}%" if b["clv_mean"] is not None else "CLV —"
        lines.append(f"🎯 {b['sport']} blend: {b['blend']:.2f} ({clv_s}, n={b['n']})")
    if s["pending"]:
        lines.append(f"⏳ Без результата: {s['pending']}"
                     + (f" (ручной расчёт: {s['needs_manual']})" if s["needs_manual"] else ""))

    def leg(t, why):
        a = _analysis(t)
        market_s = (f"рынок {a['implied'] * 100:.0f}%" if a["implied"] else "рынок —")
        ev_s = f"EV {a['ev'] * 100:+.1f}%" if a["ev"] is not None else "EV —"
        return (f"• [{t['source']}] {_esc(t['home'])} — {_esc(t['away'])}: "
                f"{_esc(t['bet'])} @{t['price']:.2f}\n"
                f"  модель {pct(a['prob'])} против {market_s} · {ev_s} — {why}")

    if rep["top_missed"]:
        lines += ["", "❌ *Топ-3 промаха* (самые уверенные):"]
        lines += [leg(t, "рынок оказался прав, перевес модели не реализовался")
                  for t in rep["top_missed"]]
    if rep["top_won"]:
        lines += ["", "✅ *Топ-3 захода* (максимальный edge):"]
        lines += [leg(t, "цена конторы отстала от оценки модели")
                  for t in rep["top_won"]]
    if rep["real"]:
        lines += ["", "💰 *Реальные ставки:*"]
        for r in rep["real"]:
            mark = {"won": "✅", "lost": "❌", "void": "↩️"}.get(r["actual_result"], "•")
            clv = f" · CLV {r['clv'] * 100:+.2f}%" if r["clv"] is not None else ""
            pnl = f" · P&L {r['pnl'] * 100:+.2f}% банка" if r["pnl"] is not None else ""
            lines.append(f"{mark} {_esc(r['match'])}: {r['market']} {r['side']} "
                         f"{r['point'] or ''} @{r['odds']:.2f}{pnl}{clv}")
    if rep.get("shadow") is not None:
        from . import real_bets as rb
        lines += ["", rb.render_shadow(rep["shadow"])]
    cg = rep.get("conf_grades") or {}
    if any(cg.values()):
        lines += ["", "👁️ *Советы модели по категориям* (все советы дня, аналитика без P&L):"]
        for sp, title in (("nhl", "NHL"), ("nba", "NBA")):
            for g in cg.get(sp) or []:
                wr = f"{g['winrate'] * 100:.0f}%" if g["winrate"] is not None else "—"
                ev = f"EV {g['avg_ev'] * 100:+.1f}%" if g["avg_ev"] is not None else "EV —"
                cl = (f"CLV {g['avg_clv'] * 100:+.1f}%" if g["avg_clv"] is not None
                      else "CLV —")
                lines.append(f"• {title} {g['confidence']}: {g['n']} ног, "
                             f"{g['won']} зашло ({wr}), {ev}, {cl}")
    if rep.get("lag"):
        from .pari_lag import start_label
        lines += ["", "⚡ *Lag-сигналы* (Pinnacle ушла, Пари ещё нет; прематч и первые 5 мин после старта):"]
        for s in rep["lag"]:
            when = start_label(s.get("mins_to_start", 10 ** 9))
            lines.append(f"• {s.get('start_human', '')} · {_esc(s['home'])} — "
                         f"{_esc(s['away'])}: {s['market']} "
                         f"{s['side']} {s['point']} кэф {s['odds0']:.2f}→{s['odds1']:.2f} "
                         f"за {s['gap_min']} мин, Пари {s['price']:.2f} "
                         f"EV {s['ev'] * 100:+.1f}%{when}")
    if rep.get("lag_started"):
        lines += ["", "▶ *Матч идёт ≥5 мин* (лаг-сигнал скрыт):"]
        for r in rep["lag_started"]:
            lines.append(f"• {_esc(r['home'])} — {_esc(r['away'])}: "
                         f"матч идёт ({-r['mins_to_start']} мин после старта)")
    return "\n".join(lines)
