"""Аналитика советов «можно» по категориям рынков (19.12): группы категория×side,
push=void, ноги без результата = pending, топ-3 паттерна, отбор edge >60%/кэф≥1.25."""
from footy import settle_loop

DAY = "2026-12-18"


def _db(tmp_path, hg, ag, last, hp, ap):
    from footy import advice_journal as aj
    from footy import hockey_journal as hj
    db = aj.connect(str(tmp_path / "a.db"))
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


def _pick(db, market, side, point, price=1.9, sid=1, gid=7, conf="можно (маржа Пари)"):
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
               "point, price, prob, model, ev, confidence, advice_top) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
               (sid, gid, f"{market} {side} {point}", market, side, point, price,
                0.6, 0.6, 0.05, conf))
    db.commit()


def test_categories_void_and_pending(tmp_path):
    """reg-рынки по сумме периодов (ОТ-гол не считается), push=void,
    нога без результата — pending, а не проигрыш."""
    db = _db(tmp_path, 3, 4, "OT", (1, 1, 1), (1, 1, 1))   # осн. время 3:3
    _pick(db, "regsp", "home", "0")          # push → void
    _pick(db, "team", "home_over", "2.5")    # 3 > 2.5 → won
    _pick(db, "regtot", "over", "5.5")       # 6 > 5.5 → won
    _pick(db, "spreads", "home", "-1.5")     # с ОТ: 3-4-1.5 < 0 → lost
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (2, ?, 8, 'H2', 'A2', ?)",
               (DAY + "T18:00:00+00:00", DAY + "T21:00:00Z"))
    _pick(db, "team", "home_over", "2.5", sid=2, gid=8)   # результата нет
    rep = settle_loop.picks_analytics(db, DAY)
    assert rep["n"] == 5 and rep["pending"] == 1
    by = {(g["category"], g["side"]): g for g in rep["groups"]}
    sp = by[("spread", "home")]
    assert sp["n"] == 2 and sp["void"] == 1 and sp["lost"] == 1 and sp["won"] == 0
    assert sp["winrate"] == 0.0 and sp["verdict"] == "❌ не работает"
    assert by[("team_total", "home_over")]["won"] == 1
    assert by[("total", "over")]["won"] == 1
    assert ("win", "home") not in by
    db.close()


def test_patterns_and_edge_selection_and_render(tmp_path):
    db = _db(tmp_path, 3, 1, "REG", (1, 1, 1), (0, 1, 0))
    _pick(db, "team", "home_over", "1.5", price=1.4)
    _pick(db, "team", "home_over", "2.5", price=1.4)
    _pick(db, "team", "away_over", "2.5", price=2.2)      # 1 < 2.5 → lost
    _pick(db, "regsp", "home", "-1.5", price=1.9)         # 2-1.5 > 0 → won
    _pick(db, "regtot", "under", "3.5", price=1.3)        # осн. 4 > 3.5 → lost
    rep = settle_loop.picks_analytics(db, DAY)
    tt = rep["patterns"]["team_total"]
    assert tt[0]["name"] == "ИТБ фаворита дома (кэф < 1.5)" and tt[0]["n"] == 2
    assert tt[0]["winrate"] == 1.0
    assert any(p["name"].startswith("ИТБ аутсайдера") and p["lost"] == 1 for p in tt)
    recs = {(g["category"], g["side"]) for g in rep["recommendations"]}
    assert recs == {("team_total", "home_over"), ("spread", "home")}
    text = settle_loop.render_picks_analytics(rep)
    assert "Индивидуальные тоталы" in text and "Форы" in text
    assert "ИТБ дома: 2 ног, 2 зашло (100%)" in text
    assert "✅ работает" in text and "❌ не работает" in text
    assert "🎯 Работает и даёт edge" in text
    db.close()


def test_other_confidence_excluded(tmp_path):
    db = _db(tmp_path, 3, 1, "REG", (1, 1, 1), (0, 1, 0))
    _pick(db, "ml", "home", "", conf="валуй")
    rep = settle_loop.picks_analytics(db, DAY)
    assert rep["n"] == 0 and rep["groups"] == []
    assert "— пока нет" in settle_loop.render_picks_analytics(rep)
    db.close()
