"""🧊 Периоды P1/P2/P3 в отчёте (спека 21.12): статистика периодных ног дня
(n/won/winrate/avg_odds, n<5 → ⚠️ мало данных) + фактический счёт по
периодам из nhl_results (+OT/SO). Наблюдение — не гейт премиума/песочницы.
Грейд периодных ног — существующий hj.outcome (ptot/team_totals_pN/spreads_pN)."""
from datetime import datetime, timezone

from footy import advice_journal as aj, hockey_journal as hj, settle_loop

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "per.db"))
    db.executescript(hj.SCHEMA)
    return db


def _game(db, gid, hp, ap, last="REG"):
    db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
               "VALUES (?,?,?,?,?)",
               ("2026-12-20T18:00:00+00:00", gid, f"H{gid}", f"A{gid}",
                "2026-12-20T20:00:00Z"))
    sid = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
    db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, "
               "p1, p2, p3, hp1, ap1, hp2, ap2, hp3, ap3) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (gid, sum(hp), sum(ap), last, hp[0] + ap[0], hp[1] + ap[1],
                hp[2] + ap[2], hp[0], ap[0], hp[1], ap[1], hp[2], ap[2]))
    return sid


def _leg(db, sid, gid, market, side, point, label, price=1.8):
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
               "point, price, prob, model, ev, confidence, advice_top) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
               (sid, gid, label, market, side, point, price, 0.6, 0.6, 0.08,
                "можно (маржа Пари)"))


def test_period_stats_and_scores(tmp_path):
    db = _db(tmp_path)
    for i in range(10):
        hp = (1, 1, 1) if i < 8 else (0, 1, 1)
        sid = _game(db, i, hp, (0, 0, 1))
        _leg(db, sid, i, "ptot", "1_over", "0.5", "ТБ 0.5 (1-й период)")
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert "🧊 Периоды" in text
    assert "P1: 10 ног, 8 зашло (80%)" in text
    assert "avg кэф 1.80" in text
    assert "P1 1:0 · P2 1:0 · P3 1:1" in text
    g = rep["periods"]["stats"][0]
    assert g["period"] == 1 and g["n"] == 10 and g["won"] == 8
    assert g["low_n"] is False
    db.close()


def test_small_n_badge_and_ot_mark(tmp_path):
    db = _db(tmp_path)
    for i in range(3):
        sid = _game(db, i, (0, 1, 0), (0, 0, 1), last="OT" if i == 0 else "REG")
        _leg(db, sid, i, "team_totals_p2", "team1_over", "0.5",
             "ИТБ1 0.5 (2-й период)", price=1.9)
    db.commit()
    text = settle_loop.render_report(settle_loop.morning_report(db, date=DAY, now=NOW))
    assert "P2: 3 ног, 3 зашло (100%)" in text
    assert "⚠️ мало данных" in text
    assert "(OT)" in text
    db.close()


def test_no_period_legs_scores_only(tmp_path):
    db = _db(tmp_path)
    _game(db, 1, (1, 0, 2), (0, 1, 1))
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert rep["periods"]["stats"] == []
    assert "🧊 Периоды" in text and "P1:" not in text
    assert "P1 1:0 · P2 0:1 · P3 2:1" in text
    db.close()
