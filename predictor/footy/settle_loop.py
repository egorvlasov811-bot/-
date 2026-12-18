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
from typing import Optional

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
    still_open = db.execute("SELECT COUNT(*) FROM betting_journal WHERE kind='tip' "
                            "AND result IS NULL").fetchone()[0]
    out = {"date": day, "graded": graded, "real_settled": settled_real,
           "needs_manual": manual, "still_open": still_open,
           "recalibrated": recalibrated}
    logger.info("%s: grade=%s, real=%s, needs_manual=%s, open=%s, recalibrated=%s",
                day, graded, len(settled_real), len(manual), still_open, recalibrated)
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

    real = []
    try:
        for r in db.execute("SELECT * FROM real_bets WHERE date=? "
                            "AND actual_result != 'open'", (day,)):
            real.append(dict(r))
            if r["clv"] is not None:
                clvs.append(r["clv"])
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
    return {"date": day, "lag": lag, "lag_started": lag_started,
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
    if rep.get("lag"):
        lines += ["", "⚡ *Lag-сигналы* (Pinnacle ушла, Пари ещё нет; только прематч):"]
        for s in rep["lag"]:
            m = s.get("mins_to_start", 10 ** 9)
            when = (f" ⏰ скоро старт (через {m} мин)" if 0 <= m < 30
                    else f" · старт через {m} мин")
            lines.append(f"• {s.get('start_human', '')} · {_esc(s['home'])} — "
                         f"{_esc(s['away'])}: {s['market']} "
                         f"{s['side']} {s['point']} кэф {s['odds0']:.2f}→{s['odds1']:.2f} "
                         f"за {s['gap_min']} мин, Пари {s['price']:.2f} "
                         f"EV {s['ev'] * 100:+.1f}%{when}")
    if rep.get("lag_started"):
        lines += ["", "▶ *Матч идёт* (лаг-сигнал скрыт — детектор только прематч):"]
        for r in rep["lag_started"]:
            lines.append(f"• {_esc(r['home'])} — {_esc(r['away'])}: "
                         f"матч идёт ({-r['mins_to_start']} мин после старта)")
    return "\n".join(lines)
