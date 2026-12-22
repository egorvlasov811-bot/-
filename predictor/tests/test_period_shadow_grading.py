"""Грейдинг периодных ног (спека 22.12): hj.outcome totals_pN + team_periods
в _real_result; периодные ноги extra_lines → shadow (record_shadow_extra +
бэкфилл), закрываются evening-settle; таблица категорий за 7 дней
(период/премиум/валуй/можно) с winrate/CLV. Только отображение/статистика:
банк, EV-расчёт и гейты не меняются."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from footy import advice_journal as aj, hockey_journal as hj
from footy import extra_markets, picks, real_bets as rb, settle_loop

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
DAY = "2026-12-21"
HOME, AWAY = "Boston Bruins", "Toronto Maple Leafs"


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "pg.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(rb.SCHEMA)
    db.executescript(extra_markets.SCHEMA)
    db.executescript(picks.SCHEMA)
    return db


def _game(db, hp=(1, 0, 2, 1, 0, 1), p=(3, 3, 1)):
    sid = db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, "
                     "start) VALUES (?,?,?,?,?)",
                     (NOW.isoformat(), 11, HOME, AWAY,
                      DAY + "T20:00:00Z")).lastrowid
    db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, p1, p2, p3, "
               "hp1, ap1, hp2, ap2, hp3, ap3) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (11, sum(hp[0::2]), sum(hp[1::2]), "REG", *p, *hp))
    return sid


def _extra(db, market, side, point, fair=0.6, ru=1.9, taken=None, home=HOME,
           away=AWAY, start=DAY + "T20:00:00Z"):
    db.execute("INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, "
               "market, side, point, fair, ru, ev, home, away, start) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               ("hockey", "hash", taken or NOW.isoformat(), market, side, point,
                fair, ru, fair * ru - 1, home, away, start))


def _shadow_row(db, market, side, point, ev=0.4, result="open", clv=None,
                date=DAY, origin="shadow", fair_prob=0.6, odds=1.9):
    return rb.add_bet(db, date=date, sport="nhl", match=f"{HOME} vs {AWAY}",
                      market=market, side=side, point=point, stake_pct=0,
                      odds=odds, fair_prob=fair_prob, ev=ev, origin=origin,
                      now=NOW) if result == "open" else _settled(
                          db, market, side, point, ev, result, clv, date,
                          origin, fair_prob, odds)


def _settled(db, market, side, point, ev, result, clv, date, origin, fair_prob,
             odds):
    bid = rb.add_bet(db, date=date, sport="nhl", match=f"{HOME} vs {AWAY}",
                     market=market, side=side, point=point, stake_pct=0,
                     odds=odds, fair_prob=fair_prob, ev=ev, origin=origin,
                     now=NOW)
    db.execute("UPDATE real_bets SET actual_result=?, clv=? WHERE id=?",
               (result, clv, bid))
    return bid


def test_outcome_period_totals_and_team_periods():
    assert hj.outcome("totals_p1", "over", "1.5", 5, 2, "REG",
                      periods=(3, 3, 1)) == 1
    assert hj.outcome("totals_p1", "under", "1.5", 5, 2, "REG",
                      periods=(3, 3, 1)) == -1
    assert hj.outcome("totals_p2", "over", "3", 5, 2, "REG",
                      periods=(3, 3, 1)) == 0          # push
    assert hj.outcome("totals_p1", "over", "1.5", 5, 2, "REG",
                      periods=(None, 3, 1)) is None   # нет голов периода
    tp = (1, 0, 2, 1, 0, 1)
    assert hj.outcome("team_totals_p1", "team1_over", "0.5", 5, 2, "REG",
                      team_periods=tp) == 1
    assert hj.outcome("team_totals_p2", "team2_under", "1.5", 5, 2, "REG",
                      team_periods=tp) == 1
    assert hj.outcome("spreads_p1", "home", "-0.5", 5, 2, "REG",
                      team_periods=tp) == 1
    assert hj.outcome("spreads_p1", "away", "-0.5", 5, 2, "REG",
                      team_periods=tp) == -1


def test_real_result_grades_period_rows(tmp_path):
    db = _db(tmp_path)
    _game(db)
    db.commit()
    for market, side, point, want in (
            ("team_totals_p1", "team1_over", "0.5", "won"),
            ("team_totals_p2", "team2_over", "1.5", "lost"),
            ("spreads_p1", "home", "-0.5", "won"),
            ("totals_p1", "over", "1.5", "won")):
        row = dict(db.execute("SELECT * FROM real_bets WHERE id=?",
                              (_shadow_row(db, market, side, point),)).fetchone())
        assert settle_loop._real_result(db, row) == want
    db.execute("UPDATE nhl_results SET hp1=NULL, ap1=NULL, p1=NULL")
    db.commit()
    row = dict(db.execute("SELECT * FROM real_bets WHERE market='totals_p1' "
                          "LIMIT 1").fetchone())
    assert settle_loop._real_result(db, row) is None   # без голов — open
    db.close()


def test_record_shadow_extra_dedup_and_nba_skip(tmp_path):
    db = _db(tmp_path)
    _extra(db, "team_totals_p1", "team1_over", "0.5")
    _extra(db, "team_totals_p1", "team1_over", "0.5",
           taken=(NOW - timedelta(hours=1)).isoformat())   # старая — дедуп
    _extra(db, "totals_p1", "over", "1.5")
    _extra(db, "team_totals", "home_over", "2.5")          # не периодный — мимо
    db.commit()
    v = SimpleNamespace(game=SimpleNamespace(home=HOME, away=AWAY,
                                             start=DAY + "T20:00:00Z"))
    assert rb.record_shadow_extra(db, v, "nhl", now=NOW) == 2
    assert rb.record_shadow_extra(db, v, "nhl", now=NOW) == 0
    assert rb.record_shadow_extra(db, v, "nba", now=NOW) == 0
    rows = db.execute("SELECT market, stake_pct, origin FROM real_bets "
                      "WHERE origin='shadow'").fetchall()
    assert len(rows) == 2 and all(r["stake_pct"] == 0 for r in rows)
    db.close()


def test_backfill_idempotent(tmp_path):
    db = _db(tmp_path)
    _extra(db, "team_totals_p1", "team1_over", "0.5")
    _extra(db, "spreads_p1", "home", "-0.5", start="2026-12-20T20:00:00Z")
    db.commit()
    assert rb.backfill_shadow_extra(db, now=NOW) == 2
    assert rb.backfill_shadow_extra(db, now=NOW) == 0
    days = [r[0] for r in db.execute("SELECT date FROM real_bets ORDER BY date")]
    assert days == ["2026-12-20", "2026-12-21"]
    db.close()


def test_evening_settle_closes_period_shadow(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _game(db)
    bid = _shadow_row(db, "team_totals_p1", "team1_over", "0.5")
    db.commit()
    monkeypatch.setattr(picks, "grade", lambda db, now=None: 0)
    monkeypatch.setattr(settle_loop, "_refresh_results", lambda db: None)
    out = settle_loop.evening_settle(db, date=DAY, now=NOW)
    assert {"id": bid, "result": "won", "clv": None} in out["real_settled"]
    r = db.execute("SELECT actual_result FROM real_bets WHERE id=?",
                   (bid,)).fetchone()
    assert r["actual_result"] == "won"
    db.close()


def test_period_closing_from_extra_lines(tmp_path):
    db = _db(tmp_path)
    _game(db)
    _extra(db, "team_totals_p1", "team1_over", "0.5", fair=0.6, ru=2.0,
           taken="2026-12-21T18:00:00+00:00")   # за 2 ч до старта матча
    bid = _shadow_row(db, "team_totals_p1", "team1_over", "0.5", odds=1.9)
    db.commit()
    row = dict(db.execute("SELECT * FROM real_bets WHERE id=?", (bid,)).fetchone())
    assert rb.resolve_closing(db, row) == 2.0
    rb.settle_bet(db, bid, "won", now=NOW)
    r = db.execute("SELECT clv FROM real_bets WHERE id=?", (bid,)).fetchone()
    assert abs(r["clv"] - (1.9 / 2.0 - 1)) < 1e-9
    db.close()


def test_category_table_precedence_and_stats(tmp_path):
    db = _db(tmp_path)
    _settled(db, "team_totals_p1", "team1_over", "0.5", 0.40, "won", 0.05,
             DAY, "shadow", 0.6, 1.9)                      # период (EV+40%)
    _settled(db, "ml", "home", "", 0.05, "won", None, DAY, "shadow", 0.85, 1.4)
    _settled(db, "regsp", "home", "-1.5", 0.10, "lost", -0.02, DAY, "shadow",
             0.6, 2.1)                                    # валуй
    _shadow_row(db, "regtot", "over", "5.5", ev=0.05)      # можно, open
    _settled(db, "regtot", "under", "4.5", 0.01, "won", None, DAY, "shadow",
             0.6, 1.9)                                    # слабый — мимо
    db.execute("INSERT INTO real_bets (created_at, date, sport, match, market, "
               "side, point, stake_pct, odds, fair_prob, ev, actual_result, origin) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (NOW.isoformat(), DAY, "nhl", f"{HOME} vs {AWAY}", "ml", "home",
                "", 0.0, 1.9, 0.6, 0.10, "won", "manual"))   # manual — мимо таблицы
    _settled(db, "ml", "home", "", 0.10, "won", None, "2026-12-13", "shadow",
             0.6, 1.9)                                    # старше окна
    db.commit()
    cats = settle_loop.category_table(db, DAY)
    assert [c["name"] for c in cats] == ["период", "премиум", "валуй", "можно"]
    per, prem, val, mogu = cats
    assert (per["n"], per["won"], per["winrate"], per["avg_clv"]) == \
        (1, 1, 1.0, 0.05)
    assert (prem["n"], prem["winrate"]) == (1, 1.0)   # EV 5%, но p≥80% → премиум
    assert (val["n"], val["winrate"], val["avg_clv"]) == (1, 0.0, -0.02)
    assert (mogu["n"], mogu["open"], mogu["winrate"]) == (1, 1, None)
    text = settle_loop.render_category_table(cats)
    assert "*📊 Категории за 7 дней (winrate/CLV):*" in text
    assert "• период: n=1, ✅1 ❌0 ↩️0 ⏳0, winrate 100%, avg CLV +5.0% (n=1)" in text
    assert "нет ставок модельных контуров" in \
        settle_loop.render_category_table(settle_loop.category_table(db, "2026-12-01"))
    db.close()
