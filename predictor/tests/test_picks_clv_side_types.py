"""picks-CLV не падает на строковых side ('over'/'under'/'X2'/'1X'/'12'/
'home_over'/'away_under', в т.ч. lowercase 'x2' из real_bets-стиля) и
группирует по (market, side) как есть."""
from datetime import timedelta

from footy import settle_loop
from test_blend_market_side import NOW

LEGS = [
    ("regtot", "over", "5.5"),
    ("regtot", "under", "5.5"),
    ("regdc", "X2", ""),
    ("regdc", "1X", ""),
    ("regdc", "12", ""),
    ("regdc", "x2", ""),          # lowercase, как хранит real_bets.add_bet
    ("team", "home_over", "2.5"),
    ("team", "away_under", "2.5"),
]


def test_picks_clv_side_types(tmp_path):
    from footy import advice_journal as aj, hockey_journal as hj
    db = aj.connect(str(tmp_path / "st.db"))
    db.executescript(hj.SCHEMA)
    day = (NOW - timedelta(days=1)).date().isoformat()
    for i, (m, s, pt) in enumerate(LEGS):
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (day + "T18:00:00+00:00", i, f"H{i}", f"A{i}", day + "T20:00:00Z"))
        sid = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best) VALUES (?,?,?,?,?,?,?)", (sid, i, m, s, pt, 0.6, 1.6))
        db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
                   "point, price, prob, model, ev, confidence, advice_top) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                   (sid, i, f"{m} {s} {pt}", m, s, pt, 1.5, 0.6, 0.6, -0.1,
                    "можно (маржа Пари)"))
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (day + "T19:00:00+00:00", i, f"H{i}", f"A{i}", day + "T20:00:00Z"))
        sid2 = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best) VALUES (?,?,?,?,?,?,?)", (sid2, i, m, s, pt, 0.6, 1.6))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (i, 2, 3, "REG"))
    db.commit()
    groups = settle_loop._picks_clv_groups(db, "nhl")   # не должно бросить
    assert set(groups) == {(m, s) for m, s, _ in LEGS}
    assert all(len(v) == 1 for v in groups.values())
    assert all(abs(v[0] - (1.5 * 0.6 - 1)) < 1e-9 for v in groups.values())
    assert settle_loop._picks_clv_groups(db, "nba") == {}   # таблиц нет — пусто
    db.close()
