"""Идемпотентность blend (20.12, вариант А): повторный evening-settle /
update_calibration на том же наборе ног даёт ТОТ ЖЕ blend, а не LR-дрейф
(0.792 → 0.776 за два прогона — баг до фикса)."""
from datetime import timedelta

from footy import calibration as cal, settle_loop
from test_blend_market_side import NOW


def _fixture(tmp_path):
    from footy import advice_journal as aj, hockey_journal as hj
    db = aj.connect(str(tmp_path / "id.db"))
    db.executescript(hj.SCHEMA)
    day = (NOW - timedelta(days=1)).date().isoformat()
    for i in range(12):
        for hour, fair in (("18:00", 0.6), ("19:00", 0.6)):
            db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                       "VALUES (?,?,?,?,?)",
                       (day + f"T{hour}:00+00:00", i, f"H{i}", f"A{i}",
                        day + "T20:00:00Z"))
            sid = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
            db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, "
                       "point, fair, best) VALUES (?,?,?,?,?,?,?)",
                       (sid, i, "regsp", "away", "1.5", fair, 1.6))
            if hour == "18:00":
                db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, "
                           "side, point, price, prob, model, ev, confidence, advice_top) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                           (sid, i, f"Фора A{i} +1.5", "regsp", "away", "1.5", 1.5,
                            0.6, 0.6, -0.1, "можно (маржа Пари)"))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (i, 2, 2, "REG"))
    db.commit()
    return db


def test_picks_clv_idempotent_blend(tmp_path):
    db = _fixture(tmp_path)
    groups = settle_loop._picks_clv_groups(db, "nhl")
    clvs = groups[("regsp", "away")]
    r1 = cal.update_calibration("NHL", clvs, db=db, now=NOW,
                                market="regsp", side="away")
    r2 = cal.update_calibration("NHL", clvs, db=db, now=NOW,
                                market="regsp", side="away")
    assert r1["new"] == r2["new"]                      # нет дрейфа от числа прогонов
    assert r1["new"] == cal.blend_from_data(0.8, -0.1, 12)
    # полный settle дважды — тот же вес в таблице
    settle_loop.evening_settle(db, now=NOW)
    b1 = cal.get_blend("NHL", db, "regsp", "away")
    settle_loop.evening_settle(db, now=NOW)
    b2 = cal.get_blend("NHL", db, "regsp", "away")
    assert b1 == b2
    assert db.execute("SELECT COUNT(*) FROM coupons").fetchone()[0] == 0
    db.close()
