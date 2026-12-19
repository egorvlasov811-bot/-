"""Рабочие паттерны (market, side) советов «можно» за 7 дней: отбор
winrate≥60% / кэф≥1.3 / n≥5, топ-5 в утреннем отчёте, pattern_winrate в
preliminary — только отображение, не гейт (EV/prob не зависят)."""
from datetime import datetime, timedelta, timezone

from footy import hockey_journal as hj, preliminary_picks as pp, settle_loop

NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
CONF = "можно (маржа Пари)"


def _db(tmp_path):
    from footy import advice_journal as aj
    db = aj.connect(str(tmp_path / "p.db"))
    db.executescript(hj.SCHEMA)
    db.execute("ALTER TABLE nhl_lines ADD COLUMN ru REAL")   # в hj.SCHEMA её нет
    return db


def _leg(db, gid, day, market, side, point, won, price=1.31):
    """Нога + результат: spreads away +1.5 выигрывает при hg−ag ≤ 1;
    team home_over 2.5 — при 3 голах дома в осн. время."""
    start = day + "T20:00:00Z"
    db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
               "VALUES (?,?,?,?,?)",
               (day + "T18:00:00+00:00", gid, f"H{gid}", f"A{gid}", start))
    sid = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
               "point, price, prob, model, ev, confidence, advice_top) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
               (sid, gid, f"{market} {side} {point}", market, side, point, price,
                0.6, 0.6, 0.05, CONF))
    if market == "spreads":
        hg, ag = (2, 2) if won else (4, 2)
        hp, ap = ((1, 1, 0), (1, 1, 0)) if won else ((2, 1, 1), (1, 1, 0))
    elif market == "regtot":
        hg, ag = (4, 3) if won else (2, 2)
        hp, ap = ((2, 1, 1), (1, 1, 1)) if won else ((1, 1, 0), (1, 1, 0))
    else:
        hg, ag = (3, 1) if won else (2, 1)
        hp, ap = ((1, 1, 1), (0, 1, 0)) if won else ((1, 1, 0), (0, 1, 0))
    db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, p1, p2, p3, "
               "hp1, ap1, hp2, ap2, hp3, ap3) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (gid, hg, ag, "REG", hp[0] + ap[0], hp[1] + ap[1], hp[2] + ap[2],
                hp[0], ap[0], hp[1], ap[1], hp[2], ap[2]))
    db.commit()


def _fill(db):
    gid = 0
    for i in range(12):   # spreads away: 10/12 = 83%, кэф 1.31 → рабочий
        gid += 1
        day = (NOW - timedelta(days=i % 7)).date().isoformat()
        _leg(db, gid, day, "spreads", "away", "1.5", i < 10)
    for i in range(10):   # team home_over: 4/10 = 40% → не рабочий
        gid += 1
        day = (NOW - timedelta(days=i % 7)).date().isoformat()
        _leg(db, gid, day, "team", "home_over", "2.5", i < 4)
    for i in range(3):    # regtot over: 2/3, n < 5 → не рабочий
        gid += 1
        day = (NOW - timedelta(days=i % 7)).date().isoformat()
        _leg(db, gid, day, "regtot", "over", "5.5", i < 2, price=1.6)
    return gid


def test_selection_filters_and_top5(tmp_path):
    db = _db(tmp_path)
    _fill(db)
    pats = settle_loop.working_patterns(db, days=7, now=NOW)
    assert [(p["market"], p["side"]) for p in pats] == [("spreads", "away")]
    p = pats[0]
    assert p["n"] == 12 and p["won"] == 10
    assert abs(p["winrate"] - 10 / 12) < 1e-9
    assert abs(p["avg_price"] - 1.31) < 1e-9
    assert p["label"] == "Форы на выезде"
    text = settle_loop.render_patterns(pats, days=7)
    assert "Форы на выезде: 12 ног, 10 зашло (83%)" in text
    assert "ср. кэф 1.31" in text and "✅ работает" in text
    db.close()


def test_low_winrate_and_small_n_excluded(tmp_path):
    db = _db(tmp_path)
    _fill(db)
    pats = {(p["market"], p["side"]) for p in settle_loop.working_patterns(db, now=NOW)}
    assert ("team", "home_over") not in pats     # winrate 40% < 60%
    assert ("regtot", "over") not in pats        # n=3 < 5
    db.close()


def test_morning_block_and_preliminary_display_only(tmp_path):
    db = _db(tmp_path)
    _fill(db)
    rep = settle_loop.morning_report(db, now=NOW)
    assert rep["patterns"] and rep["patterns"][0]["n"] == 12
    text = settle_loop.render_report(rep)
    assert "🎯 Рабочие паттерны (последние 7 дней):" in text
    assert "Форы на выезде: 12 ног, 10 зашло (83%)" in text
    # будущий матч с ногой того же паттерна: pattern_winrate в payload и render
    start = (NOW + timedelta(hours=3)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
               "VALUES (?,?,?,?,?)", (NOW.isoformat(), 999, "H999", "A999", start))
    sid = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
               "fair, best, ru) VALUES (?, 999, 'spreads', 'away', '1.5', .6, 1.4, 1.35)",
               (sid,))
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
               "point, price, prob, model, ev, confidence, advice_top) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
               (sid, 999, "Фора A999 +1.5", "spreads", "away", "1.5", 1.35,
                0.7, 0.7, 0.05, CONF))
    db.commit()
    picks = pp.collect_picks(db, now=NOW)
    leg = [p for p in picks if p["game_id"] == 999][0]
    assert abs(leg["pattern_winrate"] - 10 / 12) < 1e-9 and leg["pattern_n"] == 12
    # display-only: EV/prob/is_value не зависят от паттерна
    assert leg["ev"] == leg["prob_adj"] * leg["price"] - 1
    assert "📊 паттерн winrate: 83% (12 ног)" in pp.render(picks)
    # нога другого паттерна — None
    other = [p for p in picks if p["game_id"] != 999]
    assert all(p["pattern_winrate"] is None for p in other)
    db.close()
