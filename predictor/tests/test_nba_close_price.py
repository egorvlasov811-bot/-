"""Спека 24.12 (когерентный фикс, вариант 1): close_price NBA picks —
основной источник us_odds (последняя до старта, join по алиасу basketball→nba
и home/away+дате), fallback nba_results.close_ml_h/a для ml; нет данных →
NULL без crash. status/sport/settled_at не трогаются."""
from datetime import datetime, timedelta, timezone

import pytest

from footy import advice_journal as aj, basketball_journal as bj, picks, us_odds

NOW = datetime.now(timezone.utc)
DAY = NOW.date().isoformat()
KO = (NOW - timedelta(hours=3)).isoformat()
START = KO


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "nc.db"))
    db.executescript(us_odds.SCHEMA)
    db.executescript(bj.SCHEMA)
    return db


def _pick(db, bet):
    cur = db.execute(
        "INSERT INTO picks (created_at, source, sport, home, away, bet, grp, prob, "
        "price, kickoff, status, result) "
        "VALUES (?, 'paper', 'basketball', 'H', 'A', ?, 'totals', 0.6, 1.85, ?, "
        "'PLAY', 1)", (NOW.isoformat(), bet, KO))
    db.commit()
    return db.execute("SELECT * FROM picks WHERE id=?", (cur.lastrowid,)).fetchone()


def _us(db, market, side, point, price, taken=None, start=START):
    db.execute("INSERT OR REPLACE INTO us_odds (sport, home, away, start, market, "
               "side, point, book, price, taken_at) VALUES ('nba','H','A',?,?,?,?,?,?,?)",
               (start, market, side, point, "draftkings", price,
                taken or (NOW - timedelta(hours=4)).isoformat()))
    db.commit()


def test_ml_close_from_us_then_fallback_nba_results(tmp_path):
    db = _db(tmp_path)
    r = _pick(db, "Победа H")
    _us(db, "ml", "home", "", 1.31)
    assert picks.resolve_close_us(db, r) == pytest.approx(1.31)
    db.execute("DELETE FROM us_odds")
    db.commit()
    db.execute("INSERT INTO nba_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, 'H', 'A', ?)", (NOW.isoformat(), START))
    db.execute("INSERT INTO nba_results (game_id, hs, as_, close_ml_h, close_ml_a) "
               "VALUES (7, 100, 90, 1.25, 3.4)")
    db.commit()
    assert picks.resolve_close_us(db, r) == pytest.approx(1.25)   # fallback close_ml_h


def test_totals_close_from_us_by_bet_mapping(tmp_path):
    db = _db(tmp_path)
    r = _pick(db, "ТБ 220.5")
    _us(db, "totals", "over", "220.5", 1.90)
    _us(db, "totals", "under", "220.5", 1.95)   # не та сторона — не берём
    assert picks.resolve_close_us(db, r) == pytest.approx(1.90)
    # более поздний матч тех же команд не перекрывает closing раннего
    later = (NOW + timedelta(days=1)).isoformat()
    _us(db, "totals", "over", "220.5", 2.50,
        taken=(NOW + timedelta(days=1, hours=-1)).isoformat(), start=later)
    assert picks.resolve_close_us(db, r) == pytest.approx(1.90)


def test_no_data_close_stays_null_no_crash(tmp_path):
    db = _db(tmp_path)
    r = _pick(db, "ТБ 220.5")
    assert picks.resolve_close_us(db, r) is None
    pid = r["id"]
    picks.backfill_nba_close(db)
    row = db.execute("SELECT close_price, status, sport FROM picks WHERE id=?",
                     (pid,)).fetchone()
    assert row["close_price"] is None        # не выдумываем
    assert row["status"] == "PLAY" and row["sport"] == "basketball"


def test_graded_picks_clv_uses_us_close_not_line(tmp_path):
    """close_total/close_spread — линия, не кэф: CLV грейднутых ног считается
    против us_odds closing; нет us-цены → clv=None (не −99%)."""
    from footy import settle_loop
    db = _db(tmp_path)
    db.execute("INSERT INTO nba_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, 'H', 'A', ?)", (NOW.isoformat(), START))
    db.execute("INSERT INTO nba_picks (snapshot_id, game_id, label, market, side, "
               "point, price, prob, model, ev) "
               "VALUES (1, 7, 'ТБ 220.5', 'totals', 'over', '220.5', 1.85, 0.6, 0.6, 0.05)")
    db.execute("INSERT INTO nba_results (game_id, hs, as_, close_total) "
               "VALUES (7, 230, 200, 220.5)")
    _us(db, "totals", "over", "220.5", 1.90)
    db.commit()
    leg = [l for l in settle_loop._graded_picks(db, DAY, "nba")
           if l["market"] == "totals"][0]
    assert leg["outcome"] == 1
    assert leg["clv"] == pytest.approx(1.85 / 1.90 - 1)
    db.execute("DELETE FROM us_odds")
    db.commit()
    leg = [l for l in settle_loop._graded_picks(db, DAY, "nba")
           if l["market"] == "totals"][0]
    assert leg["clv"] is None                # линии close_total не хватает
