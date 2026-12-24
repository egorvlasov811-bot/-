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

import json
import logging
import os
import re
import sqlite3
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


def _report_day(date: Optional[str], now: datetime) -> str:
    """Авто-дата morning-report (спека 22.12): до 12:00 МСК — вчерашний день
    (ночные матчи 2–5 утра лежат в нём по UTC-дате старта), после — сегодняшний
    (дневные/вечерние матчи). Явный --date всегда приоритетнее. Evening-settle
    остаётся на _target_day (всегда вчера)."""
    if date:
        return _target_day(date, now)
    msk = now.astimezone(MSK)
    if msk.hour < 12:
        return (msk - timedelta(days=1)).date().isoformat()
    return msk.date().isoformat()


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
                       periods=(r.get("p1"), r.get("p2"), r.get("p3")),
                       team_periods=(r.get("hp1"), r.get("ap1"), r.get("hp2"),
                                     r.get("ap2"), r.get("hp3"), r.get("ap3")))
    else:
        tp = tuple(r.get(c) for c in bj.QUARTER_COLS)   # p1_h,p1_a,…,p4_a
        per = tuple((tp[i] + tp[i + 1]) if tp[i] is not None and tp[i + 1] is not None
                    else None for i in range(0, 8, 2))
        o = bj.outcome(market, side, row["point"] or "", r["hs"], r["as_"],
                       periods=per, team_periods=tp)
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


def _picks_clv_groups(db, sport: str) -> Dict[tuple, list]:
    """CLV по ВСЕМ ногам picks (не только поставленным): нога считается только
    при наличии closing-цены (NHL — предматчевый fair последнего снимка,
    NBA — close_* из результатов). Группировка (market, side); дедуп ноги —
    последний снимок дня (_graded_picks). Чистое обучение, без ставок/pnl."""
    s_t = "nhl_snapshots" if sport == "nhl" else "nba_snapshots"
    r_t = "nhl_results" if sport == "nhl" else "nba_results"
    try:
        days = [r[0] for r in db.execute(
            f"SELECT DISTINCT substr(s.start,1,10) d FROM {s_t} s "
            f"JOIN {r_t} r ON r.game_id = s.game_id ORDER BY d")]
    except sqlite3.OperationalError:
        return {}
    groups: Dict[tuple, list] = {}
    for day in days:
        for l in _graded_picks(db, day, sport):
            if l["clv"] is None:
                continue
            groups.setdefault((l["market"], l["side"]), []).append(l["clv"])
    return groups


def _log_blend(sp: str, rep: dict, mk, sd) -> None:
    label = " ".join(x for x in (sp, mk, sd) if x)
    if rep["updated"]:
        logger.info("Calibration update: %s blend %.2f→%.2f "
                    "(CLV mean %+.1f%%, n=%s)",
                    label, rep["old"], rep["new"], rep["clv_mean"] * 100, rep["n"])
    else:
        logger.info("Calibration: %s blend без изменений (%s)", label, rep["reason"])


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
            rows = db.execute(
                "SELECT clv, market, side FROM real_bets WHERE sport=? AND "
                "actual_result IN ('won','lost') AND clv IS NOT NULL "
                "AND origin != 'shadow' "
                "ORDER BY date DESC, id DESC LIMIT ?",
                (sp, calibration.BLEND_WINDOW)).fetchall()
            clvs = [r["clv"] for r in rows]
            groups: Dict[tuple, list] = {}
            for r in rows:
                groups.setdefault((r["market"], r["side"]), []).append(r["clv"])
            # специфичные (market, side) строки + sport-level fallback по всем CLV
            for (mk, sd), gclvs in sorted(groups.items(), key=lambda kv: str(kv[0])):
                rep = calibration.update_calibration(sp, gclvs, db=db, now=now,
                                                     market=mk, side=sd)
                blend_updates.append(rep)
                _log_blend(sp, rep, mk, sd)
            rep = calibration.update_calibration(sp, clvs, db=db, now=now)
            blend_updates.append(rep)
            _log_blend(sp, rep, None, None)
    except Exception as e:
        logger.error("blend calibration: %s", e)
    try:   # обучение blend из CLV всех ног picks (20.12): строгие гейты дают
        # мало ставок, но наблюдения есть по всем советам; ставок не создаёт
        from . import calibration
        for sp in ("nhl", "nba"):
            try:   # одна битая группа/спорт не роняет весь settle
                groups = _picks_clv_groups(db, sp)
            except Exception as e:
                logger.error("picks-CLV %s: %s", sp, e)
                continue
            for (mk, sd), clvs in sorted(groups.items(), key=lambda kv: str(kv[0])):
                rep = calibration.update_calibration(sp.upper(), clvs, db=db,
                                                     now=now, market=mk, side=sd)
                blend_updates.append(rep)
                _log_blend(sp.upper(), rep, mk, sd)
    except Exception as e:
        logger.error("picks-CLV blend: %s", e)
    try:   # разрез home/away по ИТБ — для пересмотра после 10+ ставок с CLV
        _record_team_totals(db)
    except Exception as e:
        logger.error("team totals: %s", e)
    try:   # воронка отбора (24.12): статистика тени по (sport, market, side)
        from . import funnel
        funnel.compute_funnel_stats(db, now=now)
    except Exception as e:
        logger.error("funnel: %s", e)
    still_open = db.execute("SELECT COUNT(*) FROM betting_journal WHERE kind='tip' "
                            "AND result IS NULL").fetchone()[0]
    out = {"date": day, "graded": graded, "real_settled": settled_real,
           "needs_manual": manual, "still_open": still_open,
           "recalibrated": recalibrated, "blend_updates": blend_updates}
    logger.info("%s: grade=%s, real=%s, needs_manual=%s, open=%s, recalibrated=%s",
                day, graded, len(settled_real), len(manual), still_open, recalibrated)
    try:   # 💰 банк / 🔍 факт-чек / 🧊 периоды — только отображение
        out.update(report_extras(db, day))
    except Exception as e:
        logger.error("report extras: %s", e)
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
            v = {"home": 1, "draw": 0, "away": -1}.get(side)
            return None if v is None else (1 if v == sgn(hg - ag) else -1)
        if market == "regdc":
            ok = {"1X": hg >= ag, "X2": ag >= hg,
                  "12": hg != ag}.get((side or "").upper())
            return None if ok is None else (1 if ok else -1)
        try:
            x = float(point)
        except (TypeError, ValueError):
            return None
        if market == "regtot":
            return sgn(hg + ag - x) * (1 if side == "over" else -1)
        if market == "regsp":
            return sgn((hg - ag if side == "home" else ag - hg) + x)
        if "_" not in side:
            return None
        team, ou = side.split("_")
        return sgn((hg if team == "home" else ag) - x) * (1 if ou == "over" else -1)
    return hj.outcome(market, side, point, r["hg"], r["ag"], r.get("last_period"),
                      periods=(r.get("p1"), r.get("p2"), r.get("p3")),
                      team_periods=(r.get("hp1"), r.get("ap1"), r.get("hp2"),
                                    r.get("ap2"), r.get("hp3"), r.get("ap3")))


def _graded_picks(db, day: str, sport: str) -> List[dict]:
    """Ноги советов дня из {sport}_picks (последний снимок по
    (game_id, market, side, point)) с исходом и CLV; без результата —
    outcome=None. NHL: osn. время = hp1+hp2+hp3 vs ap1+…, закрытие —
    последний предматчевый fair из *_lines; NBA: счёт с ОТ, close_*."""
    from . import hockey_journal as hj, basketball_journal as bj
    s_t, p_t, r_t = (("nhl_snapshots", "nhl_picks", "nhl_results") if sport == "nhl"
                     else ("nba_snapshots", "nba_picks", "nba_results"))
    try:
        rows = db.execute(
            f"SELECT p.*, s.start, s.taken_at, s.home, s.away FROM {p_t} p "
            f"JOIN {s_t} s ON s.id = p.snapshot_id "
            f"WHERE substr(s.start,1,10)=? AND p.snapshot_id = ("
            f"SELECT MAX(p2.snapshot_id) FROM {p_t} p2 JOIN {s_t} s2 ON s2.id=p2.snapshot_id "
            f"WHERE p2.game_id=p.game_id AND p2.market=p.market AND p2.side=p.side "
            f"AND p2.point=p.point AND substr(s2.start,1,10)=?)", (day, day)).fetchall()
    except Exception:
        return []
    out = []
    for p in rows:
        leg = {"game_id": p["game_id"], "label": p["label"], "market": p["market"],
               "side": p["side"], "point": p["point"] or "", "price": p["price"],
               "ev": p["ev"], "confidence": p["confidence"] or "—",
               "outcome": None, "clv": None}
        r = db.execute(f"SELECT * FROM {r_t} WHERE game_id=?", (p["game_id"],)).fetchone()
        if r is not None:
            r = dict(r)
            closing = None
            if sport == "nhl":
                hp = [r.get(k) for k in ("hp1", "hp2", "hp3")]
                ap = [r.get(k) for k in ("ap1", "ap2", "ap3")]
                reg = (sum(hp), sum(ap)) if all(x is not None for x in hp + ap) else None
                leg["outcome"] = _nhl_pick_outcome(p, r, reg)
                cf = hj._closing(db, p["game_id"], p["start"], p["taken_at"],
                                 (p["market"], p["side"], p["point"]))
                closing = 1.0 / cf if cf else None
            else:
                leg["outcome"] = bj.outcome(p["market"], p["side"], p["point"] or "",
                                            r["hs"], r["as_"])
                if p["market"] == "ml":
                    closing = r.get("close_ml_h" if p["side"] == "home" else "close_ml_a")
                elif p["market"] in ("spreads", "totals"):
                    # close_spread/close_total — ЛИНИЯ, не кэф: closing берём
                    # из us_odds (последняя до старта цена); нет → clv=None
                    from . import us_odds
                    c = us_odds.closing_for_leg(db, "nba", p["home"], p["away"],
                                                p["market"], p["side"],
                                                p["point"] or "", day)
                    closing = c["price"] if c else None
            if closing and closing > 1.0 and p["price"]:
                leg["clv"] = p["price"] / closing - 1.0
        out.append(leg)
    return out


def grade_picks_by_confidence(db, day: str, sport: str) -> List[dict]:
    """Грейдинг ВСЕХ советов модели из {sport}_picks за день по категориям
    confidence: n/won/winrate/avg_ev/avg_clv. Аналитика (stake=0), не банк.
    Нога берётся из последнего снимка дня по (game_id, market, side, point);
    без результата — пропускается. NHL: osn. время = hp1+hp2+hp3 vs ap1+…;
    закрытие — последний предматчевый fair из *_lines. NBA: счёт с ОТ,
    закрытие — close_* из nba_results."""
    groups: Dict[str, dict] = {}
    for leg in _graded_picks(db, day, sport):
        o = leg["outcome"]
        if o is None or not leg["price"]:
            continue
        g = groups.setdefault(leg["confidence"],
                              {"n": 0, "won": 0, "lost": 0, "void": 0,
                               "ev": [], "clv": []})
        g["n"] += 1
        g[{1: "won", 0: "void", -1: "lost"}[o]] += 1
        if leg["ev"] is not None:
            g["ev"].append(leg["ev"])
        if leg["clv"] is not None:
            g["clv"].append(leg["clv"])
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


# ------------------------------------------------------------------ аналитика категорий
_CATEGORY = {"ml": "win", "reg1x2": "win", "regdc": "win",
             "team": "team_total", "regsp": "spread", "spreads": "spread",
             "regtot": "total", "totals": "total"}
_CAT_RU = {"win": "Победы", "team_total": "Индивидуальные тоталы (ИТБ/ИТМ)",
           "spread": "Форы", "total": "Тоталы", "other": "Прочее"}
_SIDE_RU = {"home": "дома", "away": "на выезде", "over": "больше", "under": "меньше",
            "home_over": "ИТБ дома", "away_over": "ИТБ на выезде",
            "home_under": "ИТМ дома", "away_under": "ИТМ на выезде",
            "draw": "ничья (осн.)", "1X": "1X (осн.)", "X2": "X2 (осн.)",
            "12": "12 (осн.)"}
# (категория, имя паттерна, предикат(side, point, price)) — топ-3 по числу ног
_PATTERNS = [
    ("team_total", "ИТБ фаворита дома (кэф < 1.5)",
     lambda s, p, pr: s == "home_over" and pr < 1.5),
    ("team_total", "ИТБ аутсайдера на выезде (кэф > 2.0)",
     lambda s, p, pr: s == "away_over" and pr > 2.0),
    ("team_total", "ИТБ дома", lambda s, p, pr: s == "home_over"),
    ("team_total", "ИТБ на выезде", lambda s, p, pr: s == "away_over"),
    ("team_total", "ИТМ дома", lambda s, p, pr: s == "home_under"),
    ("team_total", "ИТМ на выезде", lambda s, p, pr: s == "away_under"),
    ("spread", "минусовая фора на фаворита дома",
     lambda s, p, pr: s == "home" and p < 0),
    ("spread", "плюсовая фора на аутсайдера",
     lambda s, p, pr: s == "away" and p > 0),
    ("spread", "плюсовая фора дома", lambda s, p, pr: s == "home" and p > 0),
    ("spread", "минусовая фора на выезде", lambda s, p, pr: s == "away" and p < 0),
    ("total", "тотал меньше", lambda s, p, pr: s == "under"),
    ("total", "тотал больше", lambda s, p, pr: s == "over"),
    ("win", "победа дома", lambda s, p, pr: s == "home"),
    ("win", "победа на выезде", lambda s, p, pr: s == "away"),
    ("win", "ничья (осн.)", lambda s, p, pr: s == "draw"),
    ("win", "1X (осн.)", lambda s, p, pr: s == "1X"),
    ("win", "X2 (осн.)", lambda s, p, pr: s == "X2"),
    ("win", "12 (осн.)", lambda s, p, pr: s == "12"),
]


def _verdict(winrate: Optional[float]) -> str:
    if winrate is None:
        return "— нет решённых ног"
    if winrate > 0.60:
        return "✅ работает"
    if winrate >= 0.40:
        return "⚠️ нейтрально"
    return "❌ не работает"


def _agg(legs: List[dict]) -> dict:
    g = {"n": 0, "won": 0, "lost": 0, "void": 0, "prices": [], "ev": [], "clv": []}
    for l in legs:
        g["n"] += 1
        g[{1: "won", 0: "void", -1: "lost"}[l["outcome"]]] += 1
        g["prices"].append(l["price"])
        if l["ev"] is not None:
            g["ev"].append(l["ev"])
        if l["clv"] is not None:
            g["clv"].append(l["clv"])
    dec = g["won"] + g["lost"]
    avg = lambda xs: sum(xs) / len(xs) if xs else None
    return {"n": g["n"], "won": g["won"], "lost": g["lost"], "void": g["void"],
            "winrate": (g["won"] / dec) if dec else None,
            "avg_price": avg(g["prices"]), "avg_ev": avg(g["ev"]),
            "avg_clv": avg(g["clv"]), "verdict": _verdict((g["won"] / dec) if dec else None)}


def picks_analytics(db, day: str, sport: str = "nhl",
                    confidence: str = "можно") -> dict:
    """Аналитика ног confidence за день: группы категория×side (winrate по
    решённым, push=void), топ-3 паттерна на категорию и отбор «работает и
    даёт edge» (winrate > 60% и ср. кэф ≥ 1.25). Аналитика, не банк."""
    legs = [l for l in _graded_picks(db, day, sport)
            if l["confidence"].startswith(confidence)]
    done = [l for l in legs if l["outcome"] is not None and l["price"]]
    groups: Dict[tuple, List[dict]] = {}
    for l in done:
        groups.setdefault((_CATEGORY.get(l["market"], "other"), l["side"]), []).append(l)
    order = {"win": 0, "team_total": 1, "spread": 2, "total": 3, "other": 4}
    greps = []
    for (cat, side), ls in groups.items():
        g = _agg(ls)
        g.update({"category": cat, "side": side})
        greps.append(g)
    greps.sort(key=lambda g: (order[g["category"]], -g["n"]))
    patterns: Dict[str, list] = {}
    for cat, name, pred in _PATTERNS:
        ls = [l for l in done if _CATEGORY.get(l["market"], "other") == cat
              and pred(l["side"], float(l["point"] or 0), l["price"])]
        if ls:
            g = _agg(ls)
            g["name"] = name
            patterns.setdefault(cat, []).append(g)
    for cat in patterns:
        patterns[cat].sort(key=lambda g: (-g["n"], -(g["winrate"] or 0)))
        patterns[cat] = patterns[cat][:3]
    recs = [g for g in greps if g["winrate"] is not None and g["winrate"] > 0.60
            and g["avg_price"] >= 1.25]
    return {"day": day, "sport": sport, "confidence": confidence,
            "n": len(legs), "pending": len(legs) - len(done),
            "groups": greps, "patterns": patterns, "recommendations": recs}


def render_picks_analytics(rep: dict) -> str:
    pc = lambda x: "—" if x is None else f"{x * 100:.0f}%"
    pe = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    lines = [f"📊 Аналитика советов «{rep['confidence']}…» — {rep['sport'].upper()} "
             f"за {rep['day']}",
             f"Ног: {rep['n']}, с результатом: {rep['n'] - rep['pending']}, "
             f"без результата: {rep['pending']}. Push=void; winrate — по решённым ногам."]
    for cat in ("win", "team_total", "spread", "total", "other"):
        gs = [g for g in rep["groups"] if g["category"] == cat]
        if not gs:
            continue
        lines += ["", f"{_CAT_RU[cat]}:"]
        for g in gs:
            lines.append(
                f"  {_SIDE_RU.get(g['side'], g['side'])}: {g['n']} ног, {g['won']} зашло "
                f"({pc(g['winrate'])}), ср. кэф {g['avg_price']:.2f}, EV {pe(g['avg_ev'])}, "
                f"CLV {pe(g['avg_clv'])} → {g['verdict']}"
                + (f" (void {g['void']})" if g["void"] else ""))
        for g in rep["patterns"].get(cat, []):
            lines.append(
                f"    · {g['name']}: {g['n']} ног, {g['won']} зашло ({pc(g['winrate'])}), "
                f"кэф {g['avg_price']:.2f} → {g['verdict']}")
    lines += ["", "🎯 Работает и даёт edge (winrate > 60% и ср. кэф ≥ 1.25):"]
    if rep["recommendations"]:
        for g in rep["recommendations"]:
            lines.append(f"  {_CAT_RU[g['category']]} · {_SIDE_RU.get(g['side'], g['side'])}: "
                         f"{g['won']}/{g['won'] + g['lost']} ({pc(g['winrate'])}), "
                         f"кэф {g['avg_price']:.2f}")
    else:
        lines.append("  — пока нет")
    lines += ["", "Нога = последний снимок дня по (матч, рынок, сторона, линия). "
              "Осн. время (reg*/team) — по сумме периодов; totals/spreads/ml — с ОТ. "
              "CLV < 0 = кэф хуже закрытия: winrate сам по себе не доказывает edge. "
              "Малые выборки: выводы предварительные."]
    return "\n".join(lines)


# ------------------------------------------------------------------ рабочие паттерны
PATTERN_MIN_WR, PATTERN_MIN_ODDS, PATTERN_MIN_N = 0.60, 1.3, 5


def working_patterns(db, days: int = 7, now: Optional[datetime] = None) -> List[dict]:
    """Рабочие паттерны (market, side) советов «можно (маржа Пари)» за последние
    days дней (МСК, включая сегодня): n/won/winrate по решённым (push=void)/
    avg_odds/avg_ev. Отбор: winrate ≥ 60%, ср. кэф ≥ 1.3, n ≥ 5; сортировка по
    winrate. Аналитика для отбора человеком — НЕ гейт ставок."""
    from . import labels
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(MSK).date()
    legs: List[dict] = []
    for i in range(days):
        day = (today - timedelta(days=i)).isoformat()
        for sp in ("nhl", "nba"):
            legs += [l for l in _graded_picks(db, day, sp)
                     if l["confidence"].startswith("можно")]
    groups: Dict[tuple, List[dict]] = {}
    for l in legs:
        if l["outcome"] is None or not l["price"]:
            continue
        groups.setdefault((l["market"], l["side"]), []).append(l)
    out = []
    for (m, s), ls in groups.items():
        g = _agg(ls)
        if g["winrate"] is None or g["winrate"] < PATTERN_MIN_WR \
                or g["avg_price"] < PATTERN_MIN_ODDS or g["n"] < PATTERN_MIN_N:
            continue
        g.update({"market": m, "side": s,
                  "label": f"{labels.market_ru(m)} {_SIDE_RU.get(s, s)}"})
        out.append(g)
    out.sort(key=lambda g: (-g["winrate"], -g["n"]))
    return out


def render_patterns(pats: List[dict], days: int = 7,
                    top: Optional[int] = None) -> str:
    lines = [f"🎯 Рабочие паттерны (последние {days} дней):"]
    if not pats:
        lines.append("— пока нет (нужно n≥5, winrate≥60%, ср. кэф≥1.3)")
        return "\n".join(lines)
    for g in (pats[:top] if top else pats):
        ev = f"EV {g['avg_ev'] * 100:+.1f}%" if g["avg_ev"] is not None else "EV —"
        lines.append(f"• {g['label']}: {g['n']} ног, {g['won']} зашло "
                     f"({g['winrate'] * 100:.0f}%), ср. кэф {g['avg_price']:.2f}, "
                     f"{ev} ✅ работает")
    return "\n".join(lines)


COMBO_WR = 0.70            # комбо только из паттернов с winrate > 70%
COMBO_ODDS_LO, COMBO_ODDS_HI = 2.5, 3.5
COMBO_MAX = 5


def build_combo_candidates(db, day: str, days: int = 7,
                           now: Optional[datetime] = None) -> List[dict]:
    """🎲 Комбо-кандидаты из рабочих паттернов (спека 22.12, ТОЛЬКО наблюдение,
    не ставка): ноги дня с winrate паттерна > 70%, по 2-3 из РАЗНЫХ матчей,
    общий кэф 2.5-3.5, каждая нога EV > 0; сортировка по joint probability."""
    from itertools import combinations
    pats = {(g["market"], g["side"]): g["winrate"]
            for g in working_patterns(db, days=days, now=now)
            if g["winrate"] is not None and g["winrate"] > COMBO_WR}
    if not pats:
        return []
    legs = []
    for s_t, p_t in (("nhl_snapshots", "nhl_picks"), ("nba_snapshots", "nba_picks")):
        try:
            rows = db.execute(
                f"SELECT s.home, s.away, p.label, p.market, p.side, p.point, "
                f"p.model, p.price FROM {p_t} p JOIN {s_t} s ON s.id=p.snapshot_id "
                f"WHERE substr(s.start,1,10)=? AND p.snapshot_id=("
                f"SELECT MAX(p2.snapshot_id) FROM {p_t} p2 JOIN {s_t} s2 "
                f"ON s2.id=p2.snapshot_id WHERE p2.game_id=p.game_id "
                f"AND p2.market=p.market AND p2.side=p.side AND p2.point=p.point "
                f"AND substr(s2.start,1,10)=?)", (day, day)).fetchall()
        except sqlite3.Error:
            continue
        for r in rows:
            wr = pats.get((r["market"], r["side"]))
            if wr is None or not r["price"] or r["model"] is None:
                continue
            ev = r["model"] * r["price"] - 1
            if ev <= 0:
                continue
            legs.append({"home": r["home"], "away": r["away"], "label": r["label"],
                         "price": r["price"], "prob": r["model"], "ev": ev,
                         "winrate": wr})
    out = []
    for n in (2, 3):
        for combo in combinations(legs, n):
            if len({(c["home"], c["away"]) for c in combo}) != n:
                continue
            odds = 1.0
            joint = 1.0
            for c in combo:
                odds *= c["price"]
                joint *= c["prob"]
            if not (COMBO_ODDS_LO <= odds <= COMBO_ODDS_HI):
                continue
            out.append({"legs": list(combo), "odds": round(odds, 2),
                        "joint": joint, "ev": joint * odds - 1})
    out.sort(key=lambda c: -c["joint"])
    return out[:COMBO_MAX]


def render_combo_candidates(combos: list) -> str:
    lines = ["", "*🎲 Комбо-кандидаты (из рабочих паттернов):*"]
    if not combos:
        lines.append("— пока нет (паттерны winrate>70%, 2-3 ноги разных матчей, "
                     "кэф 2.5-3.5)")
        return "\n".join(lines)
    for c in combos:
        legs_s = " + ".join(f"{_esc(l['label'])} @{l['price']:.2f}" for l in c["legs"])
        lines.append(f"• {legs_s}")
        lines.append(f"  кэф {c['odds']:.2f}, joint p={c['joint'] * 100:.0f}%, "
                     f"EV{c['ev'] * 100:+.1f}%")
    return "\n".join(lines)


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


def bank_board(db) -> List[dict]:
    """Балансы счетов песочницы для отчёта: pnl считается от старта
    (колонки pnl_pct в sb_accounts нет), <5000 → низкий баланс.
    Только отображение — расчёт ставок не трогает."""
    from . import sandbox
    try:
        rows = db.execute("SELECT name, balance FROM sb_accounts "
                          "ORDER BY balance DESC").fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        bal = r["balance"] or 0.0
        out.append({"name": r["name"], "balance": bal,
                    "pnl_pct": (bal - sandbox.START) / sandbox.START * 100.0,
                    "low": bal < 5000})
    return out


def match_facts(db, matches) -> List[dict]:
    """Факт-чек матчей отчёта: последняя строка nhl_team_form по каждой
    команде (B2B / travel / вратарь DF×MP / серия поражений) + травмы звёзд
    из nhl_injuries. Только отображение — EV/prob не меняет."""
    out = []
    for home, away in matches:
        flags = []
        for team in (home, away):
            own = []
            try:
                tf = db.execute("SELECT * FROM nhl_team_form WHERE team=? "
                                "ORDER BY taken_at DESC LIMIT 1", (team,)).fetchone()
            except sqlite3.Error:
                tf = None
            if tf is None:   # NBA-форма: те же флаги, кроме вратарей/travel
                try:
                    tf = db.execute("SELECT * FROM nba_team_form WHERE team=? "
                                    "ORDER BY taken_at DESC LIMIT 1",
                                    (team,)).fetchone()
                except sqlite3.Error:
                    tf = None
            if tf is not None:
                tf = dict(tf)
                if tf.get("b2b_flag"):
                    own.append("⚠️ B2B")
                if (tf.get("travel_km") or 0) > 1000:
                    own.append(f"✈️ travel {tf['travel_km']:.0f}км")
                if tf.get("goalie_status") == "confirmed" and tf.get("goalie"):
                    own.append(f"Вратарь: {tf['goalie']} (CONFIRMED)")
                elif tf.get("goalie") and tf.get("mp_goalie") \
                        and tf["goalie"] != tf["mp_goalie"]:
                    own.append(f"⚠️ вратарь: {tf['goalie']} (MP: {tf['mp_goalie']})")
                if (tf.get("losing_streak") or 0) >= 3:
                    own.append(f"🛑 серия {tf['losing_streak']} поражений")
            seen = set()
            try:
                injuries = db.execute("SELECT player, status FROM nhl_injuries "
                                      "WHERE team=? AND is_star=1 "
                                      "ORDER BY taken_at DESC", (team,)).fetchall()
            except sqlite3.Error:
                injuries = []
            for inj in injuries:
                if inj["player"] in seen:
                    continue
                seen.add(inj["player"])
                own.append(f"🏥 {inj['player']} ({inj['status']})")
            if own:
                flags.append(f"{team}: " + " ".join(own))
        if flags:
            out.append({"home": home, "away": away, "flags": flags})
    return out


def _period_of(leg: dict) -> Optional[int]:
    """Номер периода ноги: ptot — префикс side («1_over»), team_totals_pN /
    spreads_pN — суффикс market, иначе «N-й период» в label."""
    m = leg["market"]
    if m == "ptot" and "_" in (leg["side"] or ""):
        p = leg["side"].split("_")[0]
        return int(p) if p.isdigit() else None
    if m.startswith("team_totals_p") or m.startswith("spreads_p"):
        p = m.rsplit("_", 1)[1][1:]
        return int(p) if p.isdigit() else None
    hit = re.search(r"(\d)-й период", leg["label"] or "")
    return int(hit.group(1)) if hit else None


def period_breakdown(db, day: str) -> dict:
    """Периоды P1/P2/P3: статистика периодных ног дня (n/won/winrate/avg_odds,
    n<5 → мало данных) + фактический счёт по периодам из nhl_results.
    Наблюдение — в премиум/песочницу не включается."""
    stats: Dict[int, dict] = {}
    for leg in _graded_picks(db, day, "nhl"):
        p = _period_of(leg)
        if p not in (1, 2, 3):
            continue
        g = stats.setdefault(p, {"n": 0, "won": 0, "prices": []})
        g["n"] += 1
        if leg["outcome"] == 1:
            g["won"] += 1
        if leg["price"]:
            g["prices"].append(leg["price"])
    groups = []
    for p in sorted(stats):
        g = stats[p]
        groups.append({"period": p, "n": g["n"], "won": g["won"],
                       "winrate": g["won"] / g["n"],
                       "avg_odds": round(sum(g["prices"]) / len(g["prices"]), 2)
                       if g["prices"] else None,
                       "low_n": g["n"] < 5})
    scores = []
    try:
        rows = db.execute(
            "SELECT s.home, s.away, r.* FROM nhl_results r JOIN nhl_snapshots s "
            "ON s.id = (SELECT MAX(id) FROM nhl_snapshots x "
            "WHERE x.game_id = r.game_id) WHERE substr(s.start,1,10)=?",
            (day,)).fetchall()
    except sqlite3.Error:
        rows = []
    for r in rows:
        if any(r[k] is None for k in ("hp1", "ap1", "hp2", "ap2", "hp3", "ap3")):
            continue
        scores.append({"home": r["home"], "away": r["away"],
                       "hp1": r["hp1"], "ap1": r["ap1"], "hp2": r["hp2"],
                       "ap2": r["ap2"], "hp3": r["hp3"], "ap3": r["ap3"],
                       "last_period": r["last_period"]})
    return {"stats": groups, "scores": scores}


LIVE_ANTILIST = [
    {"rule": "P3: фаворит ведёт в 1 шайбу дома → ИТБ 0.5 фаворита",
     "stat": "43% (n=23)", "verdict": "СТОП"},
    {"rule": "P2: ведение в 2+ → расслабление", "stat": "61%", "verdict": "не брать"},
    {"rule": "Камбэк-победа фаворита в лайве", "stat": "39% (n=124)",
     "verdict": "не брать"},
    {"rule": "Фаворит 1.81+ в гору", "stat": "победа 28%", "verdict": "антилист"},
]


def report_extras(db, day: str) -> dict:
    """Блоки отчёта (банк / факт-чек / периоды / антилист лайва) по матчам
    дня из советов betting_journal и real_bets; антилист — статическая
    справка (лайв-состояний в прематч-контуре нет), не гейт."""
    matches, seen = [], set()
    for r in db.execute("SELECT home, away FROM betting_journal WHERE kind='tip' "
                        "AND substr(event_date,1,10)=? ORDER BY id", (day,)):
        key = (r["home"], r["away"])
        if key not in seen:
            seen.add(key)
            matches.append(key)
    for r in db.execute('SELECT "match" FROM real_bets WHERE date=?', (day,)):
        parts = (r["match"] or "").split(" vs ")
        if len(parts) == 2 and tuple(parts) not in seen:
            seen.add(tuple(parts))
            matches.append(tuple(parts))
    return {"bank": bank_board(db), "facts": match_facts(db, matches),
            "periods": period_breakdown(db, day), "antilist": LIVE_ANTILIST}


def render_extras(rep: dict) -> List[str]:
    """Текст блоков 💰 банк / 🔍 факт-чек / 🧊 периоды (общий для утреннего
    и вечернего отчёта)."""
    lines = []
    bank = rep.get("bank") or []
    if bank:
        lines += ["", "*💰 Банк песочницы:*"]
        for b in bank:
            low = " ⚠️ низкий баланс" if b["low"] else ""
            lines.append(f"• {_esc(b['name'])}: {b['balance']:.0f}₽ "
                         f"({b['pnl_pct']:+.1f}%){low}")
    facts = rep.get("facts") or []
    if facts:
        lines += ["", "*🔍 Факт-чек матчей:*"]
        for f in facts:
            lines.append(f"• {_esc(f['home'])} — {_esc(f['away'])}: "
                         + " · ".join(f["flags"]))
    per = rep.get("periods") or {}
    stats, scores = per.get("stats") or [], per.get("scores") or []
    if stats or scores:
        lines += ["", "*🧊 Периоды P1/P2/P3:*"]
        for g in stats:
            avg = f"{g['avg_odds']:.2f}" if g["avg_odds"] is not None else "—"
            low = " ⚠️ мало данных" if g["low_n"] else ""
            lines.append(f"P{g['period']}: {g['n']} ног, {g['won']} зашло "
                         f"({g['winrate'] * 100:.0f}%), avg кэф {avg}{low}")
        for s in scores:
            ot = f" ({s['last_period']})" if s["last_period"] in ("OT", "SO") else ""
            lines.append(f"• {_esc(s['home'])} — {_esc(s['away'])}: "
                         f"P1 {s['hp1']}:{s['ap1']} · P2 {s['hp2']}:{s['ap2']} · "
                         f"P3 {s['hp3']}:{s['ap3']}{ot}")
    anti = rep.get("antilist") or []
    if anti:
        lines += ["", "*🛑 Антилист лайва (справочно, не гейт):*"]
        for a in anti:
            lines.append(f"• {a['rule']} — {a['stat']} — {a['verdict']}")
    return lines


SHADOW_CATS = (("💎 ВАЛУЙ", 0.08, None), ("✅ МОЖНО", 0.03, 0.08),
               ("⚠️ СЛАБЫЙ", None, 0.03))
_RES_MARK = {"won": "✅", "lost": "❌", "void": "↩️", "open": "⏳"}
SHADOW_LIST_CAP = 10   # список ног в категории: дальше «… ещё N» (лимит Telegram)


UCL_WORDS = ("ucl", "champions", "лига чемпионов")


def _is_ucl(db, day: str, match: str) -> bool:
    """ЛЧ-маркер football-shadow: competition матча из vbank_cands (в
    real_bets колонки competition нет). Спека 22.12: футбол в отчёте только ЛЧ."""
    parts = (match or "").split(" vs ")
    if len(parts) != 2:
        return False
    try:
        rows = db.execute("SELECT competition FROM vbank_cands "
                          "WHERE day=? AND home=? AND away=?",
                          (day, parts[0], parts[1])).fetchall()
    except sqlite3.Error:
        return False
    return any(any(w in (r["competition"] or "").lower() for w in UCL_WORDS)
               for r in rows)


def _keep_sport(db, r) -> bool:
    """Футбол в отчёте только ЛЧ (спека 22.12, только отображение)."""
    return ((r["sport"] or "").lower() != "football"
            or _is_ucl(db, r["date"], r["match"]))


def _shadow_rows(db, day: str) -> list:
    """Shadow дня отчёта без футбола вне ЛЧ (спека 22.12, только отображение)."""
    rows = [dict(r) for r in db.execute(
        "SELECT * FROM real_bets WHERE origin='shadow' AND date=? ORDER BY id",
        (day,))]
    return [r for r in rows if _keep_sport(db, r)]


def shadow_categories(db, day: str, rows: Optional[list] = None) -> list:
    """👁️ Shadow-советы дня отчёта по категориям EV (💎≥8%, ✅3–8%, ⚠️<3%):
    n/won/lost/void/open, winrate=won/(won+lost), avg CLV по ненулевым +
    список конкретных ног с исходами. Только отображение: stake=0, EV не
    меняются. EV NULL считается слабой категорией."""
    rows = _shadow_rows(db, day) if rows is None else rows
    out = []
    for name, lo, hi in SHADOW_CATS:
        cat = [r for r in rows
               if (lo is None or (r["ev"] or 0) >= lo)
               and (hi is None or (r["ev"] or 0) < hi)]
        won = sum(1 for r in cat if r["actual_result"] == "won")
        lost = sum(1 for r in cat if r["actual_result"] == "lost")
        void = sum(1 for r in cat if r["actual_result"] == "void")
        clvs = [r["clv"] for r in cat if r["clv"] is not None]
        out.append({"name": name, "n": len(cat), "won": won, "lost": lost,
                    "void": void, "open": len(cat) - won - lost - void,
                    "winrate": won / (won + lost) if won + lost else None,
                    "avg_clv": sum(clvs) / len(clvs) if clvs else None,
                    "clv_n": len(clvs), "rows": cat})
    return out


def render_shadow_cats(cats: list) -> str:
    lines = ["", "*👁️ Shadow-советы по категориям:*"]
    if not any(c["n"] for c in cats):
        lines.append("• нет shadow-советов за день")
        return "\n".join(lines)
    for c in cats:
        wr = f"{c['winrate'] * 100:.0f}%" if c["winrate"] is not None else "—"
        cl = f"{c['avg_clv'] * 100:+.1f}%" if c["avg_clv"] is not None else "—"
        lines.append(f"{c['name']}: n={c['n']}, ✅{c['won']} ❌{c['lost']} "
                     f"↩️{c['void']} ⏳{c['open']}, winrate {wr}, "
                     f"avg CLV {cl} (n={c['clv_n']})")
        for r in c["rows"][:SHADOW_LIST_CAP]:
            sel = " ".join(x for x in (r["market"], r["side"], r["point"]) if x)
            clv = f" CLV{r['clv'] * 100:+.1f}%" if r["clv"] is not None else ""
            lines.append(f"  {_RES_MARK.get(r['actual_result'], '⏳')} "
                         f"{_esc(r['match'])}: {sel} EV{(r['ev'] or 0) * 100:+.0f}%{clv}")
        if len(c["rows"]) > SHADOW_LIST_CAP:
            lines.append(f"  … ещё {len(c['rows']) - SHADOW_LIST_CAP} ног")
    return "\n".join(lines)


def shadow_sports(db, day: str, rows: Optional[list] = None) -> list:
    """👁️ Shadow дня отчёта по спорту (NHL/NBA отдельно, футбол только ЛЧ):
    счётчики категорий 💎/✅/⚠️ + n/won/lost/void/open, winrate=won/(won+lost),
    avg CLV по ненулевым. Только отображение (спека 22.12)."""
    from . import real_bets as rb
    rows = _shadow_rows(db, day) if rows is None else rows
    out = []
    for key, title in (("NHL", "NHL"), ("NBA", "NBA"), ("football", "ЛЧ")):
        cat = [r for r in rows if rb.norm_sport(r["sport"]) == key]
        if not cat:
            continue
        won = sum(1 for r in cat if r["actual_result"] == "won")
        lost = sum(1 for r in cat if r["actual_result"] == "lost")
        void = sum(1 for r in cat if r["actual_result"] == "void")
        clvs = [r["clv"] for r in cat if r["clv"] is not None]
        value, ok, weak = (
            sum(1 for r in cat
                if (lo is None or (r["ev"] or 0) >= lo)
                and (hi is None or (r["ev"] or 0) < hi))
            for _, lo, hi in SHADOW_CATS)
        out.append({"sport": title, "n": len(cat), "won": won, "lost": lost,
                    "void": void, "open": len(cat) - won - lost - void,
                    "value": value, "ok": ok, "weak": weak,
                    "winrate": won / (won + lost) if won + lost else None,
                    "avg_clv": sum(clvs) / len(clvs) if clvs else None,
                    "clv_n": len(clvs)})
    return out


def render_shadow_sports(rows: list) -> str:
    lines = ["", "*👁️ Shadow по категориям и спорту:*"]
    for c in rows:
        wr = f"{c['winrate'] * 100:.0f}%" if c["winrate"] is not None else "—"
        cl = f"{c['avg_clv'] * 100:+.1f}%" if c["avg_clv"] is not None else "—"
        lines.append(f"{c['sport']}: 💎{c['value']} ✅{c['ok']} ⚠️{c['weak']} "
                     f"→ winrate {wr}, CLV {cl}")
    return "\n".join(lines)


VALUE_TOP_N = 10
VALUE_TOP_EV = 0.05
VALUE_TOP_DAYS = 7


def value_top(db, day: str, days: int = VALUE_TOP_DAYS) -> list:
    """📊 Топ-10 валуйных shadow-советов (EV≥5%) за days дней до дня отчёта:
    date/match/исход/кэф/EV/результат/CLV, сортировка EV DESC. Только
    отображение: расчёт EV/prob/blend не трогается."""
    d0 = (datetime.fromisoformat(day) - timedelta(days=days)).date().isoformat()
    try:
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM real_bets WHERE origin='shadow' AND ev>=? AND date>=? "
            "ORDER BY ev DESC, id DESC", (VALUE_TOP_EV, d0))]
    except sqlite3.Error:
        return []
    return [r for r in rows if _keep_sport(db, r)][:VALUE_TOP_N]


def render_value_top(rows: list) -> str:
    lines = ["", f"*📊 Топ-{VALUE_TOP_N} валуйных советов "
             f"(EV≥{VALUE_TOP_EV:.0%}) за {VALUE_TOP_DAYS} дней:*"]
    if not rows:
        lines.append(f"• нет валуйных shadow-советов за {VALUE_TOP_DAYS} дней")
        return "\n".join(lines)
    for r in rows:
        sel = " ".join(x for x in (r["market"], r["side"], r["point"]) if x)
        clv = f" CLV{r['clv'] * 100:+.1f}%" if r["clv"] is not None else " CLV —"
        lines.append(f"• {r['date']} {_esc(r['match'])}: {sel} @{r['odds']:.2f} "
                     f"EV{r['ev'] * 100:+.1f}% "
                     f"{_RES_MARK.get(r['actual_result'], '⏳')}{clv}")
    return "\n".join(lines)


CAT_DAYS = 7


def category_table(db, day: str, days: int = CAT_DAYS) -> list:
    """📊 Категории за days дней до дня отчёта: период / премиум / валуй /
    можно (приоритет в этом порядке; прочие EV-ноги в таблицу не входят).
    Источник real_bets origin IN ('shadow','strategy') — модельные контуры,
    manual-купоны не смешиваем. winrate=won/(won+lost), avg CLV по ненулевым.
    Только отображение."""
    from . import real_bets as rb, vbank
    d0 = (datetime.fromisoformat(day) - timedelta(days=days)).date().isoformat()
    try:
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM real_bets WHERE origin IN ('shadow','strategy') "
            "AND date>=? AND date<=?", (d0, day))]
    except sqlite3.Error:
        return []
    rows = [r for r in rows if _keep_sport(db, r)]
    cats = [("период", lambda r: rb._is_period_market(r["market"] or "")),
            ("премиум", lambda r: (r["fair_prob"] or 0) >= vbank.PREMIUM_MIN_P
             and (r["odds"] or 0) >= PREMIUM_MIN_PRICE and (r["ev"] or 0) > 0),
            ("валуй", lambda r: (r["ev"] or 0) >= 0.08),
            ("можно", lambda r: 0.03 <= (r["ev"] or 0) < 0.08)]
    out, taken = [], set()
    for name, pred in cats:
        cat = [r for r in rows if id(r) not in taken and pred(r)]
        taken.update(id(r) for r in cat)
        won = sum(1 for r in cat if r["actual_result"] == "won")
        lost = sum(1 for r in cat if r["actual_result"] == "lost")
        void = sum(1 for r in cat if r["actual_result"] == "void")
        clvs = [r["clv"] for r in cat if r["clv"] is not None]
        out.append({"name": name, "n": len(cat), "won": won, "lost": lost,
                    "void": void, "open": len(cat) - won - lost - void,
                    "winrate": won / (won + lost) if won + lost else None,
                    "avg_clv": sum(clvs) / len(clvs) if clvs else None,
                    "clv_n": len(clvs)})
    return out


def render_category_table(cats: list) -> str:
    lines = ["", f"*📊 Категории за {CAT_DAYS} дней (winrate/CLV):*"]
    if not any(c["n"] for c in cats):
        lines.append("• нет ставок модельных контуров за 7 дней")
        return "\n".join(lines)
    for c in cats:
        wr = f"{c['winrate'] * 100:.0f}%" if c["winrate"] is not None else "—"
        cl = f"{c['avg_clv'] * 100:+.1f}%" if c["avg_clv"] is not None else "—"
        lines.append(f"• {c['name']}: n={c['n']}, ✅{c['won']} ❌{c['lost']} "
                     f"↩️{c['void']} ⏳{c['open']}, winrate {wr}, "
                     f"avg CLV {cl} (n={c['clv_n']})")
    return "\n".join(lines)


PREMIUM_MIN_PRICE = 1.25   # спека 22.12: кэф≥1.25 для premium-блока отчёта


def premium_legs(db, day: str) -> list:
    """💎 Premium-кандидаты дня отчёта по спеке: vbank_cands src='ru',
    padj≥PREMIUM_MIN_P, price≥1.25, ev>0; home/away/bet/p/кэф/EV/used.
    Для used=1 — исход из real_bets (если строка есть; sandbox-ноги банка
    живут в picks, поэтому join может не найти — маркер тогда не ставим).
    Только отображение."""
    from . import vbank
    try:
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM vbank_cands WHERE day=? AND src='ru' AND padj>=? "
            "AND price>=? AND ev>0 ORDER BY padj DESC, home, away, bet",
            (day, vbank.PREMIUM_MIN_P, PREMIUM_MIN_PRICE))]
    except sqlite3.Error:
        return []
    for c in rows:
        try:
            _ref = json.loads(c.get("ref") or "{}")
        except (TypeError, ValueError):
            _ref = {}
        gg = _ref.get("goalie_gate")
        if isinstance(gg, (int, float)) and gg < 1.0 and _ref.get("goalie_name"):
            c["goalie_badge"] = f"🧤 projected: {_ref['goalie_name']} — conf ×{gg:.2f}"
        c["result"] = None
        if not c["used"]:
            continue
        try:
            ref = json.loads(c.get("ref") or "{}")
        except (TypeError, ValueError):
            ref = {}
        key = ref.get("key") or []
        market = key[0] if key else None
        side = key[1] if len(key) > 1 else ""
        point = str(key[2]) if len(key) > 2 and key[2] is not None else ""
        r = db.execute(
            "SELECT actual_result FROM real_bets WHERE date=? AND match=? "
            "AND market=? AND side=? AND point=? ORDER BY id DESC LIMIT 1",
            (day, f"{c['home']} vs {c['away']}", market, side, point)).fetchone()
        if r:
            c["result"] = r["actual_result"]
    return rows


def render_premium_legs(rows: list) -> str:
    from . import vbank
    lines = ["", f"*💎 Premium-ноги (p≥{vbank.PREMIUM_MIN_P:.0%}, "
             f"кэф≥{PREMIUM_MIN_PRICE:.2f}, EV>0):*"]
    if not rows:
        lines.append("• нет premium-кандидатов за день")
        return "\n".join(lines)
    from . import vbank
    for c in rows:
        mark = f" {_RES_MARK[c['result']]}" if c["result"] in _RES_MARK else ""
        anom = " ⚠️ anomaly" if c.get("anomaly") else ""
        hot = " 🔥 перегрет" if c.get("overheated") else ""
        ev = (c["ev"] * vbank.OVERHEAT_DISPLAY_FACTOR
              if c.get("overheated") else c["ev"])
        gb = f" {c['goalie_badge']}" if c.get("goalie_badge") else ""
        lines.append(f"• {_esc(c['home'])} — {_esc(c['away'])}: {_esc(c['bet'])} "
                     f"p{c['padj']:.0%} @{c['price']:.2f} EV{ev:+.1%} "
                     f"used={c['used']}{mark}{anom}{hot}{gb}")
    return "\n".join(lines)


def render_overheated(rows: list) -> str:
    """🔥 Перегретые атаки (спека 22.12, тень — не гейт): периодные атакующие
    ноги с высоким EV и горячей командой; отображаемый EV снижен на 30%."""
    from . import vbank
    lines = ["", "*🔥 Перегретые атаки (тень, не гейт):*"]
    if not rows:
        lines.append("• перегретых атак за день нет")
        return "\n".join(lines)
    for c in rows:
        ev = c["ev"] * vbank.OVERHEAT_DISPLAY_FACTOR
        lines.append(f"• {_esc(c['home'])} — {_esc(c['away'])}: {_esc(c['bet'])} "
                     f"p{c['padj']:.0%} EV{c['ev']:+.1%} → отображ. EV{ev:+.1%} "
                     f"⚠️ высокий EV ≠ winrate; ставка не блокируется")
    return "\n".join(lines)


def render_anomalies(rows: list) -> str:
    """⚠️ Аномалии Пари (спека 22.12): ноги, где Пари отклоняется от среднего
    кэфа 3+ us-БК >2%. Только отображение."""
    lines = ["", "*⚠️ Аномалии Пари (vs консенсус 3+ БК, >2%):*"]
    if not rows:
        lines.append("• аномалий за день нет")
        return "\n".join(lines)
    for c in rows:
        an = c.get("anomaly_info") or {}
        dev = (f" {an['dev'] * 100:+.1f}% vs консенсус {an['consensus']:.2f} "
               f"({an['n']} БК)") if an else ""
        lines.append(f"• {_esc(c['home'])} — {_esc(c['away'])}: {_esc(c['bet'])} "
                     f"@{c['price']:.2f} (Пари){dev}")
    return "\n".join(lines)


def morning_report(db, date: Optional[str] = None,
                   now: Optional[datetime] = None) -> dict:
    """Отчёт за день (авто-дата по МСК: до 12:00 — вчера, после — сегодня;
    явный date приоритетнее): советы betting_journal + реальные ставки.
    Ничего не рассчитывает — только читает результаты."""
    from . import advice_journal as aj
    now = now or datetime.now(timezone.utc)
    day = _report_day(date, now)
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
    from . import preliminary_picks as pp0, team_form as tf0, vbank as vb0
    from . import us_odds as us0
    seasons: Dict[str, dict] = {}
    pmeta: Dict[tuple, dict] = {}
    try:   # рынок/исход совета — из nhl/nba_picks дня (в journal только label)
        for table, snap in (("nhl_picks", "nhl_snapshots"),
                            ("nba_picks", "nba_snapshots")):
            for r in db.execute(
                    f"SELECT s.home, s.away, p.label, p.market, p.side, p.point "
                    f"FROM {table} p JOIN {snap} s ON s.id=p.snapshot_id "
                    f"WHERE substr(s.start,1,10)=?", (day,)):
                pmeta[(r["home"], r["away"], r["label"])] = dict(r)
    except sqlite3.Error:
        pass

    def _leg_trend(sport, home, away, team_side, period):
        if not period:
            return None
        sport = sport or "nhl"
        if sport not in seasons:
            seasons[sport] = tf0.season_win_rates(db, sport)
        team = away if team_side == "away" else home
        row = tf0.latest(db, team, now)
        return pp0._form_trend(seasons[sport].get(team),
                               (row or {}).get("win_rate_l10"),
                               (row or {}).get("win_rate_l5"))

    for t in tips:   # сезон/L10/L5 — только периодные советы (спека 21.12)
        period = bool(re.search(r"период|тайм|четверть", t["bet"] or ""))
        side = pp0.parse_home_away(t["bet"], t["home"], t["away"])[1]
        t["form_trend"] = _leg_trend(t["sport"], t["home"], t["away"], side, period)
        t["price_role"] = vb0.get_price_role(t.get("price"), t.get("ev"))
        pm = pmeta.get((t["home"], t["away"], t["bet"])) or {}
        t["us_best"] = us0.best_for_leg(db, t["sport"], t["home"], t["away"],
                                        pm.get("market"), pm.get("side"),
                                        pm.get("point"))
        t["anomaly_info"] = us0.anomaly_for_leg(
            db, t["sport"], t["home"], t["away"], pm.get("market"),
            pm.get("side"), pm.get("point"), t["price"])
        gm, gb, gname = vb0._goalie_gate(db, {
            "sport": t["sport"], "home": t["home"], "away": t["away"],
            "ev": t.get("ev"),
            "ref": json.dumps({"key": [pm.get("market"), pm.get("side"),
                                       pm.get("point")]})}, now)
        if 0 < gm < 1.0 and gname:
            t["goalie_badge"] = f"🧤 projected: {gname} — conf ×{gm:.2f}"
    try:   # плашки fact-check у ног отчёта (22.12, только отображение)
        for t in tips:
            t["fact_flags"], t["fact_color"] = pp0.fact_flags(
                db, t["home"], t["away"], now, sport=t["sport"])
    except Exception:
        pass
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
            real[-1]["price_role"] = vb0.get_price_role(r["odds"], r["ev"], r["market"])
            period = vb0.is_period_market(r["market"], "", None)
            side = "away" if (r["side"] or "").startswith("away") else "home"
            parts = (r["match"] or "").split(" vs ")
            if len(parts) == 2:
                real[-1]["form_trend"] = _leg_trend(
                    r["sport"], parts[0], parts[1], side, period)
                real[-1]["us_best"] = us0.best_for_leg(
                    db, r["sport"], parts[0], parts[1],
                    r["market"], r["side"], r["point"])
                real[-1]["fact_flags"], real[-1]["fact_color"] = pp0.fact_flags(
                    db, parts[0], parts[1], now, sport=r["sport"])
                real[-1]["anomaly_info"] = us0.anomaly_for_leg(
                    db, r["sport"], parts[0], parts[1],
                    r["market"], r["side"], r["point"], r["odds"])
                gm, gb, gname = vb0._goalie_gate(db, {
                    "sport": r["sport"], "home": parts[0], "away": parts[1],
                    "ev": r.get("ev"),
                    "ref": json.dumps({"key": [r["market"], r["side"], r["point"]]})}, now)
                if 0 < gm < 1.0 and gname:
                    real[-1]["goalie_badge"] = f"🧤 projected: {gname} — conf ×{gm:.2f}"
    except Exception:
        pass
    shadow, shadow_cats, sh_sports = None, [], []
    try:   # 👁️ shadow за день: агрегат + категории + разбивка по спорту
        from . import real_bets as rb
        sh_rows = _shadow_rows(db, day)   # футбол вне ЛЧ скрыт (спека 22.12)
        shadow = rb.shadow_report(db, date=day, now=now, rows=sh_rows)
        shadow_cats = shadow_categories(db, day, rows=sh_rows)
        sh_sports = shadow_sports(db, day, rows=sh_rows)
    except Exception:
        pass
    prem_legs = premium_legs(db, day)
    vtop = []
    try:   # 📊 топ-10 валуйных shadow за 7 дней — только отображение
        vtop = value_top(db, day)
    except Exception:
        pass
    cat_tbl = []
    try:   # 📊 категории за 7 дней: период/премиум/валуй/можно
        cat_tbl = category_table(db, day)
    except Exception:
        pass
    combos = []
    try:   # 🎲 комбо-кандидаты из рабочих паттернов — только наблюдение
        combos = build_combo_candidates(db, day, now=now)
    except Exception:
        pass
    anomalies = []
    try:   # ⚠️ аномалии Пари vs консенсус us (22.12, только отображение)
        from . import vbank
        for r in db.execute("SELECT * FROM vbank_cands WHERE day=? AND src='ru' "
                            "AND anomaly=1 ORDER BY home, away, bet", (day,)):
            c = dict(r)
            m, s, p = vbank._cand_key(c)
            c["anomaly_info"] = us0.anomaly_for_leg(
                db, c["sport"], c["home"], c["away"], m, s, p, c["price"])
            anomalies.append(c)
    except Exception:
        pass
    overheated = []
    try:   # 🔥 перегретые атаки (тень, не гейт) — только отображение
        overheated = [dict(r) for r in db.execute(
            "SELECT * FROM vbank_cands WHERE day=? AND src='ru' AND overheated=1 "
            "ORDER BY ev DESC", (day,))]
    except Exception:
        pass
    conf_grades = {}
    try:   # 👁️ все советы дня по категориям confidence (аналитика, не банк)
        for sp in ("nhl", "nba"):
            conf_grades[sp] = grade_picks_by_confidence(db, day, sp)
    except Exception:
        pass
    patterns = []
    try:   # 🎯 рабочие паттерны «можно» за 7 дней — обратная связь для отбора
        patterns = working_patterns(db, days=7, now=now)
    except Exception:
        pass
    extras = {"bank": [], "facts": [], "periods": {"stats": [], "scores": []},
              "antilist": LIVE_ANTILIST}
    try:   # 💰 банк / 🔍 факт-чек / 🧊 периоды — только отображение
        extras = report_extras(db, day)
    except Exception as e:
        logger.error("report extras: %s", e)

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
    blend_picks = {}
    try:
        from . import calibration
        # футбол в отчёте не показываем (спека 22.12: только ЛЧ-матчи)
        blend = [b for b in calibration.blend_board(db)
                 if b["sport"] != "FOOTBALL"]
        for sp in ("NHL", "NBA"):
            r = db.execute("SELECT market, side, blend_n FROM calibration_params "
                           "WHERE sport=? AND market IS NOT NULL AND blend_n IS NOT NULL "
                           "ORDER BY blend_n DESC LIMIT 1", (sp,)).fetchone()
            blend_picks[sp] = {"n": r["blend_n"] if r else 0,
                               "group": f"{r['market']}/{r['side']}" if r else "—",
                               "min_n": calibration.BLEND_MIN_N}
    except Exception:
        pass
    return {"date": day,
            "is_today": day == now.astimezone(MSK).date().isoformat(),
            "lag": lag, "lag_started": lag_started, "blend": blend,
            "blend_picks": blend_picks,
            "shadow": shadow, "shadow_cats": shadow_cats,
            "shadow_sports": sh_sports,
            "premium_legs": prem_legs, "value_top": vtop, "cat_table": cat_tbl,
            "combo_candidates": combos, "anomalies": anomalies,
            "overheated": overheated,
            "conf_grades": conf_grades, "patterns": patterns,
            "bank": extras["bank"], "facts": extras["facts"],
            "periods": extras["periods"], "antilist": extras["antilist"],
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
    title = "Отчёт за день" if rep.get("is_today") else "Вчерашний отчёт"
    lines = [f"📊 *{title} — {rep['date']}*",
             f"Советов: {s['n']} · зашло {s['won']} (winrate {pct(s['winrate'])}) · "
             f"P&L {s['profit']:+.2f} ед."]
    if s["avg_clv"] is not None:
        lines.append(f"Средний CLV: {s['avg_clv'] * 100:+.2f}% (n={s['clv_n']})")
    for b in rep.get("blend") or []:
        clv_s = f"CLV {b['clv_mean'] * 100:+.1f}%" if b["clv_mean"] is not None else "CLV —"
        lines.append(f"🎯 {b['sport']} blend: {b['blend']:.2f} ({clv_s}, n={b['n']})")
    for sp, d in (rep.get("blend_picks") or {}).items():
        lines.append(f"🧠 {sp} blend_n (из picks-CLV): {d['n']}/{d['min_n']} ({d['group']})")
    if s["pending"]:
        lines.append(f"⏳ Без результата: {s['pending']}"
                     + (f" (ручной расчёт: {s['needs_manual']})" if s["needs_manual"] else ""))

    def leg(t, why):
        a = _analysis(t)
        market_s = (f"рынок {a['implied'] * 100:.0f}%" if a["implied"] else "рынок —")
        ev_s = f"EV {a['ev'] * 100:+.1f}%" if a["ev"] is not None else "EV —"
        trend = (f" · сезон/L10/L5: {t['form_trend']}"
                 if t.get("form_trend") else "")
        role = f" {t['price_role']}" if t.get("price_role") else ""
        us = (f" · 🌍 @{t['us_best']['price']:.2f} ({t['us_best']['bookmaker']}) "
              f"vs @{t['price']:.2f} (Пари)" if t.get("us_best") else "")
        ff = (f" {t['fact_color']} [{', '.join(t['fact_flags'])}]"
              if t.get("fact_flags") else
              (f" {t['fact_color']}" if t.get("fact_color") else ""))
        an = t.get("anomaly_info")
        anom = (f" ⚠️ anomaly: Пари {an['dev'] * 100:+.1f}% vs консенсус "
                f"{an['consensus']:.2f} ({an['n']} БК)"
                if an and an["anomaly"] else "")
        gb = f" {t['goalie_badge']}" if t.get("goalie_badge") else ""
        return (f"• [{t['source']}] {_esc(t['home'])} — {_esc(t['away'])}: "
                f"{_esc(t['bet'])} @{t['price']:.2f} (Пари){role}{us}{ff}{anom}{gb}\n"
                f"  модель {pct(a['prob'])} против {market_s}{trend} · {ev_s} — {why}")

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
            trend = (f" · сезон/L10/L5: {r['form_trend']}"
                     if r.get("form_trend") else "")
            role = f" {r['price_role']}" if r.get("price_role") else ""
            us = (f" · 🌍 @{r['us_best']['price']:.2f} ({r['us_best']['bookmaker']}) "
                  f"vs @{r['odds']:.2f} (Пари)" if r.get("us_best") else "")
            ff = (f" {r['fact_color']} [{', '.join(r['fact_flags'])}]"
                  if r.get("fact_flags") else
                  (f" {r['fact_color']}" if r.get("fact_color") else ""))
            an = r.get("anomaly_info")
            anom = (f" ⚠️ anomaly: Пари {an['dev'] * 100:+.1f}% vs консенсус "
                    f"{an['consensus']:.2f} ({an['n']} БК)"
                    if an and an["anomaly"] else "")
            gb = f" {r['goalie_badge']}" if r.get("goalie_badge") else ""
            lines.append(f"{mark} {_esc(r['match'])}: {r['market']} {r['side']} "
                         f"{r['point'] or ''}{trend} @{r['odds']:.2f} (Пари)"
                         f"{role}{us}{ff}{anom}{gb}{pnl}{clv}")
    if rep.get("shadow") is not None:
        from . import real_bets as rb
        lines += ["", rb.render_shadow(rep["shadow"])]
    if rep.get("shadow_cats"):
        lines.append(render_shadow_cats(rep["shadow_cats"]))
    if rep.get("shadow_sports"):
        lines.append(render_shadow_sports(rep["shadow_sports"]))
    if rep.get("premium_legs") is not None:
        lines.append(render_premium_legs(rep["premium_legs"]))
    if rep.get("overheated") is not None:
        lines.append(render_overheated(rep["overheated"]))
    if rep.get("anomalies") is not None:
        lines.append(render_anomalies(rep["anomalies"]))
    if rep.get("value_top") is not None:
        lines.append(render_value_top(rep["value_top"]))
    if rep.get("cat_table"):
        lines.append(render_category_table(rep["cat_table"]))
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
    if rep.get("patterns") is not None:
        lines += ["", render_patterns(rep["patterns"], days=7, top=5)]
    if rep.get("combo_candidates") is not None:
        lines.append(render_combo_candidates(rep["combo_candidates"]))
    lines += render_extras(rep)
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
