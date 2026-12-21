"""🔍 Факт-чек NBA в отчёте (спека 21.12): match_facts берёт nba_team_form,
если NHL-строки нет — 🛑 серия / ⚠️ B2B; NHL-строка приоритетнее (регрессия
NHL-отчёта). Только отображение: summary/prob не меняются."""
from datetime import datetime, timezone

from footy import advice_journal as aj, settle_loop, team_form as tf

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"
HOME, AWAY = "Boston Celtics", "Miami Heat"


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "nbafacts.db"))
    db.executescript(tf.SCHEMA)
    db.executescript(tf.NBA_SCHEMA)
    db.execute("INSERT INTO betting_journal (ts, event_date, kind, source, home, "
               "away, bet, prob, price, stake, status, result) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (NOW.isoformat(), DAY + "T20:00:00+00:00", "tip", "us", HOME, AWAY,
                "П1", 0.7, 1.9, 0.01, "ok", 1))
    db.commit()
    return db


def _nba_form(db, team, streak=0, b2b=0):
    db.execute("INSERT INTO nba_team_form (team, taken_at, b2b_flag, win_rate_l10, "
               "win_rate_l5, losing_streak) VALUES (?,?,?,?,?,?)",
               (team, "2026-12-20T18:00:00+00:00", b2b, 0.5, 0.6, streak))


def test_nba_streak_and_b2b_in_report(tmp_path):
    db = _db(tmp_path)
    before = settle_loop.morning_report(db, date=DAY, now=NOW)
    _nba_form(db, HOME, streak=3, b2b=1)
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert "🛑 серия 3 поражений" in text
    assert "⚠️ B2B" in text
    assert rep["facts"][0]["home"] == HOME
    # отображение не меняет расчёт
    assert rep["summary"] == before["summary"]
    assert rep["top_won"][0]["prob"] == 0.7
    db.close()


def test_nhl_row_priority_over_nba(tmp_path):
    db = _db(tmp_path)
    _nba_form(db, HOME, streak=3)
    db.execute("INSERT INTO nhl_team_form (team, taken_at, b2b_flag, losing_streak) "
               "VALUES (?,?,?,?)",
               (HOME, "2026-12-20T19:00:00+00:00", 0, 0))
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["facts"] == []                 # NHL-строка чистая → флагов нет
    assert "🛑 серия 3 поражений" not in settle_loop.render_report(rep)
    db.close()


def test_no_form_no_block(tmp_path):
    db = _db(tmp_path)
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["facts"] == []
    assert "🔍 Факт-чек" not in settle_loop.render_report(rep)
    db.close()
