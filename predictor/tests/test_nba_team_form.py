"""Shadow-форма NBA (спека 21.12, шаги 1–3 по дефолтам): fill_nba_team_form
считает win_rate L10/L5, losing_streak и b2b из локальных nba_results +
nhl-аналог дедупа снимков — 0 API. Только отображение, не расчёт EV/prob."""
from datetime import datetime, timezone

from footy import advice_journal as aj, basketball_journal as bj
from footy import team_form as tf

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "nbaform.db"))
    db.executescript(bj.SCHEMA)
    return db


def _game(db, gid, home, away, day, hs, as_):
    start = f"2026-12-{day:02d}T20:00:00+00:00"
    db.execute("INSERT INTO nba_snapshots (taken_at, game_id, home, away, start) "
               "VALUES (?,?,?,?,?)",
               (f"2026-12-{day:02d}T18:00:00+00:00", gid, home, away, start))
    db.execute("INSERT INTO nba_results (game_id, hs, as_) VALUES (?,?,?)",
               (gid, hs, as_))
    return start


def test_fill_win_rates_l10_l5(tmp_path):
    db = _db(tmp_path)
    # 5 матчей H: 3 победы / 2 поражения (порядок start DESC не важен для_rates)
    for i, (hs, as_) in enumerate([(110, 100), (100, 110), (120, 110),
                                   (90, 100), (105, 95)]):
        _game(db, i, "H Team", f"Opp{i}", 10 + i, hs, as_)
    db.commit()
    n = tf.fill_nba_team_form(db, [{"home": "H Team", "away": "A Team",
                                   "start": "2026-12-20T20:00:00+00:00"}], now=NOW)
    assert n == 2
    row = db.execute("SELECT * FROM nba_team_form WHERE team='H Team'").fetchone()
    assert row["win_rate_l5"] == 0.6 and row["win_rate_l10"] == 0.6
    assert row["losing_streak"] == 0          # последний матч выигран
    assert db.execute("SELECT COUNT(*) FROM nba_team_form "
                      "WHERE team='A Team'").fetchone()[0] == 1
    db.close()


def test_b2b_flag_consecutive_days(tmp_path):
    db = _db(tmp_path)
    _game(db, 1, "H Team", "Opp1", 18, 110, 100)   # H сыграл 18.12
    _game(db, 2, "X Team", "Opp2", 18, 110, 100)   # X сыграл 18.12
    db.commit()
    tf.fill_nba_team_form(db, [
        {"home": "H Team", "away": "A1", "start": "2026-12-19T20:00:00+00:00"},
        {"home": "X Team", "away": "A2", "start": "2026-12-21T20:00:00+00:00"},
    ], now=NOW)
    h = db.execute("SELECT b2b_flag FROM nba_team_form WHERE team='H Team'").fetchone()
    x = db.execute("SELECT b2b_flag FROM nba_team_form WHERE team='X Team'").fetchone()
    assert h["b2b_flag"] == 1                  # матч за день до старта
    assert x["b2b_flag"] == 0                  # между 18 и 21 — пауза
    db.close()


def test_losing_streak_and_refresh(tmp_path):
    db = _db(tmp_path)
    for i in range(4):
        _game(db, i, "H Team", f"Opp{i}", 10 + i, 100, 110)   # 4 поражения подряд
    db.commit()
    tf.fill_nba_team_form(db, [{"home": "H Team", "away": "A",
                               "start": "2026-12-20T20:00:00+00:00"}], now=NOW)
    assert db.execute("SELECT losing_streak FROM nba_team_form "
                      "WHERE team='H Team'").fetchone()[0] == 4
    # новый выигранный матч между снимками: nba_result_form освежает строку
    _game(db, 9, "H Team", "Opp9", 19, 120, 100)
    db.commit()
    tf.nba_result_form(db)
    row = db.execute("SELECT losing_streak, win_rate_l5 FROM nba_team_form "
                     "WHERE team='H Team'").fetchone()
    assert row["losing_streak"] == 0 and row["win_rate_l5"] == 0.2
    db.close()


def test_default_entries_and_empty_db(tmp_path):
    db = _db(tmp_path)
    assert tf.fill_nba_team_form(db, now=NOW) == 0
    _game(db, 1, "H Team", "A Team", 21, 110, 100)
    db.commit()
    assert tf.fill_nba_team_form(db, now=NOW) == 2   # снимок за последние 48 ч
    db.close()
