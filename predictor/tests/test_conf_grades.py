"""Грейдинг всех советов по confidence (19.12): osn. время по сумме периодов,
push=void, группировка по confidence, бот-ROI остаётся по топ-2 (advice_top)."""
from datetime import datetime, timedelta, timezone

from footy import hockey_journal as hj, settle_loop

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
DAY = (NOW - timedelta(days=1)).date().isoformat()


def _db(tmp_path, hg, ag, last, hp, ap):
    from footy import advice_journal as aj
    db = aj.connect(str(tmp_path / "g.db"))   # picks-схема нужна morning_report
    db.executescript(hj.SCHEMA)
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, 'H', 'A', ?)",
               (DAY + "T18:00:00+00:00", DAY + "T20:00:00Z"))
    db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, p1, p2, p3, "
               "hp1, ap1, hp2, ap2, hp3, ap3) VALUES (7,?,?,?,?,?,?,?,?,?,?,?,?)",
               (hg, ag, last, hp[0] + ap[0], hp[1] + ap[1], hp[2] + ap[2],
                hp[0], ap[0], hp[1], ap[1], hp[2], ap[2]))
    db.commit()
    return db


def _pick(db, market, side, point, conf, top=0, price=1.9, ev=0.05, sid=1):
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
               "point, price, prob, model, ev, confidence, advice_top) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (sid, 7, f"{market} {side} {point}", market, side, point, price,
                0.6, 0.6, ev, conf, top))
    db.commit()


def test_ot_push_regsp_is_void_not_loss(tmp_path):
    """hg 3:4 с ОТ, но осн. время 3:3 → фора +0 (осн.) = PUSH, не loss."""
    db = _db(tmp_path, 3, 4, "OT", (1, 1, 1), (1, 1, 1))
    _pick(db, "regsp", "home", "0", "можно (маржа Пари)")
    _pick(db, "regsp", "away", "0", "можно (маржа Пари)")
    _pick(db, "ml", "home", "", "валуй")          # с ОТ — проигрыш
    g = {x["confidence"]: x for x in settle_loop.grade_picks_by_confidence(db, DAY, "nhl")}
    assert g["можно (маржа Пари)"]["n"] == 2
    assert g["можно (маржа Пари)"]["void"] == 2 and g["можно (маржа Пари)"]["lost"] == 0
    assert g["можно (маржа Пари)"]["winrate"] is None     # решённых нет
    assert g["валуй"]["lost"] == 1
    db.close()


def test_regulation_team_total_uses_periods(tmp_path):
    """ОТ-гол не должен помогать ИТБ осн. времени: reg 2:3 при hg 4:3."""
    db = _db(tmp_path, 4, 3, "OT", (1, 1, 0), (1, 1, 1))
    _pick(db, "team", "home_over", "2.5", "валуй")
    g = settle_loop.grade_picks_by_confidence(db, DAY, "nhl")[0]
    assert g["lost"] == 1 and g["won"] == 0       # в осн. время 2 гола < 2.5
    db.close()


def test_regtot_vs_totals_ot(tmp_path):
    """regtot считает осн. время (5 голов), totals — итог с ОТ (7)."""
    db = _db(tmp_path, 4, 3, "OT", (1, 1, 0), (1, 1, 1))
    _pick(db, "regtot", "over", "5.5", "валуй")
    _pick(db, "totals", "over", "5.5", "валуй")
    rows = db.execute("SELECT market FROM nhl_picks").fetchall()
    assert len(rows) == 2
    g = settle_loop.grade_picks_by_confidence(db, DAY, "nhl")[0]
    assert g["n"] == 2 and g["won"] == 1 and g["lost"] == 1
    db.close()


def test_groups_and_clv_and_morning_block(tmp_path):
    db = _db(tmp_path, 3, 1, "REG", (1, 1, 1), (0, 1, 0))
    _pick(db, "ml", "home", "", "валуй", top=1, ev=0.08)
    _pick(db, "regsp", "away", "1.5", "валуй", top=1, ev=0.06)   # reg 3:1 → away+1.5 loss
    _pick(db, "team", "home_over", "1.5", "можно (маржа Пари)", ev=-0.01)
    # закрытие из предматчевого снимка (taken_at между pick и стартом)
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (2, ?, 7, 'H', 'A', ?)",
               (DAY + "T18:30:00+00:00", DAY + "T20:00:00Z"))
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, fair, best) "
               "VALUES (2, 7, 'ml', 'home', '', 0.55, 1.9)")
    db.commit()
    grades = settle_loop.grade_picks_by_confidence(db, DAY, "nhl")
    by = {g["confidence"]: g for g in grades}
    assert by["валуй"]["n"] == 2 and by["валуй"]["won"] == 1
    assert by["валуй"]["winrate"] == 0.5
    assert by["валуй"]["avg_clv"] is not None
    assert by["можно (маржа Пари)"]["won"] == 1
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["conf_grades"]["nhl"]
    text = settle_loop.render_report(rep)
    assert "Советы модели по категориям" in text
    assert "валуй: 2 ног, 1 зашло (50%)" in text
    db.close()


def test_side_keys_spreads_ot_and_push_branches(tmp_path):
    """Регрессия на SQL-ошибки (19.12): regdc sides=1X/X2/12 (не home/away);
    spreads = (hg−ag)+point / (ag−hg)+point с ОТ (не сумма голов обеих сторон);
    team under-ветки и целые линии = push/void, не проигрыш."""
    db = _db(tmp_path, 3, 4, "OT", (1, 1, 1), (1, 1, 1))   # осн. 3:3, с ОТ 3:4
    cases = [
        ("regdc", "1X", "", 1), ("regdc", "X2", "", 1), ("regdc", "12", "", -1),
        ("spreads", "away", "1.5", 1), ("spreads", "home", "-1.5", -1),
        ("spreads", "home", "1", 0),
        ("team", "home_under", "3", 0), ("team", "home_under", "3.5", 1),
        ("team", "away_over", "3.5", -1),
        ("totals", "over", "7", 0), ("totals", "under", "7", 0),   # 3+4=7, с ОТ
        ("ptot", "1_over", "2", 0),                               # p1=2 гола
        ("team_totals_p1", "team1_over", "1", 0),                 # hp1=1
    ]
    for m, s, pt, _ in cases:
        _pick(db, m, s, pt, "можно (маржа Пари)")
    got = {(l["market"], l["side"], l["point"]): l["outcome"]
           for l in settle_loop._graded_picks(db, DAY, "nhl")}
    for m, s, pt, want in cases:
        assert got[(m, s, pt)] == want, (m, s, pt, got[(m, s, pt)], want)
    db.close()


def test_legacy_side_and_point_guards(tmp_path):
    """real_bets хранит regdc side в нижнем регистре ('x2'), а legacy team-строки
    несут ou в point ('over') без числовой линии: первое грейдим, второе — None."""
    from footy import hockey_journal as hj
    assert hj.outcome("regdc", "x2", "", 1, 3, "REG") == 1
    assert hj.outcome("regdc", "1x", "", 3, 1, "REG") == 1
    assert hj.outcome("regdc", "12", "", 2, 2, "REG") == -1
    assert hj.outcome("team", "home", "over", 3, 1, "REG") is None
    assert hj.settle("totals", "over", "over", 3, 1) is None
    assert hj.settle("spreads", "home", "", 3, 1) is None


def test_bot_report_still_top2_only(tmp_path):
    db = _db(tmp_path, 3, 1, "REG", (1, 1, 1), (0, 1, 0))
    _pick(db, "ml", "home", "", "валуй", top=1)
    _pick(db, "team", "home_over", "1.5", "не брать (маржа Пари)", top=0)
    rep = hj.report(db)
    assert rep["picks"] == 1                 # аналитическая нога не в бот-ROI
    assert rep["picks_total"] == 2
    db.close()
