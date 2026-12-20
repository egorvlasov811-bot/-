"""Обучение blend из CLV всех ног picks без ставок (20.12): 12 settled
матчей → blend_n группы 12, вес 0.8 → 0.79, купонов нет, утренняя строка 12/10."""
from datetime import timedelta

import pytest

from footy import calibration as cal, settle_loop
from test_blend_market_side import NOW


def test_picks_clv_learns_without_stakes(tmp_path):
    """12 settled матчей с picks-ногами и предматчевым fair → blend_n группы
    растёт до 12 без единой ставки; coupons/pnl не появляются; утренняя
    строка прогресса показывает 12/10."""
    from footy import advice_journal as aj, hockey_journal as hj
    db = aj.connect(str(tmp_path / "pc.db"))
    db.executescript(hj.SCHEMA)
    day = (NOW - timedelta(days=1)).date().isoformat()
    for i in range(12):
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (day + "T18:00:00+00:00", i, f"H{i}", f"A{i}", day + "T20:00:00Z"))
        sid = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best) VALUES (?,?,?,?,?,?,?)",
                   (sid, i, "regsp", "away", "1.5", 0.6, 1.6))
        db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
                   "point, price, prob, model, ev, confidence, advice_top) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                   (sid, i, f"Фора A{i} +1.5", "regsp", "away", "1.5", 1.5,
                    0.6, 0.6, -0.1, "можно (маржа Пари)"))
        # закрывающий снимок позже совета и до старта (окно _closing)
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (day + "T19:00:00+00:00", i, f"H{i}", f"A{i}", day + "T20:00:00Z"))
        sid2 = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best) VALUES (?,?,?,?,?,?,?)",
                   (sid2, i, "regsp", "away", "1.5", 0.6, 1.6))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (i, 2, 2, "REG"))
    db.commit()
    out = settle_loop.evening_settle(db, now=NOW)
    rep = next(r for r in out["blend_updates"]
               if r["sport"] == "NHL" and r["market"] == "regsp" and r["side"] == "away")
    assert rep["updated"] and rep["n"] == 12
    assert rep["new"] == pytest.approx(cal.blend_from_data(0.8, -0.1, 12))
    assert db.execute("SELECT COUNT(*) FROM coupons").fetchone()[0] == 0
    m = settle_loop.morning_report(db, now=NOW)
    assert m["blend_picks"]["NHL"]["n"] == 12
    assert "NHL blend_n (из picks-CLV): 12/10 (regsp/away)" in settle_loop.render_report(m)
    db.close()
