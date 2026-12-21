"""Статус стартового вратаря из официального NHL boxscore (спека 21.12):
fetch_nhl_goalie_status → confirmed/projected/unknown; колонка goalie_status
в nhl_team_form; хук snapshot_all за 2 ч до старта; в отчёте «Вратарь: X
(CONFIRMED)» вместо «⚠️ вратарь: X (MP: Y)». Регрессия: goalie/mp_goalie из
DF/MoneyPuck не ломаются. Только отображение — EV/prob не меняются."""
from datetime import datetime, timedelta, timezone

from footy import advice_journal as aj, hockey_journal as hj
from footy import settle_loop, team_form as tf
from footy.data import nhl

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
START = (NOW + timedelta(hours=1)).isoformat()   # внутри окна T-2ч
HOME, AWAY = "New Jersey Devils", "Nashville Predators"
DAY = "2026-12-20"


def _box(home="C. Hellebuyck", away="J. Saros"):
    def side(name):
        return {"goalies": [{"name": {"default": name}, "starter": True,
                             "toi": "00:00"},
                            {"name": {"default": "B. Backup"}, "starter": False,
                             "toi": "00:00"}]}
    return {"gameState": "PRE",
            "playerByGameStats": {"homeTeam": side(home), "awayTeam": side(away)}}


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "gs.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(tf.SCHEMA)
    return db


def _entries(start=START, confirmed=0):
    return [{"home": HOME, "away": AWAY, "start": start, "game_id": 2026020581,
             "g_home": "Connor Hellebuyck", "g_away": "Juuse Saros",
             "confirmed": confirmed}]


def _seed_form(db):
    for team, g, mp in ((HOME, "Connor Hellebuyck", "Jake Allen"),
                        (AWAY, "Juuse Saros", "Juuse Saros")):
        db.execute("INSERT INTO nhl_team_form (team, taken_at, goalie, mp_goalie) "
                   "VALUES (?,?,?,?)",
                   (team, "2026-12-21T11:00:00+00:00", g, mp))
    db.commit()


def _status(db, team):
    return dict(db.execute("SELECT * FROM nhl_team_form WHERE team=? "
                           "ORDER BY taken_at DESC LIMIT 1", (team,)).fetchone())


def test_fetch_parses_starter_and_empty_boxscore():
    calls = []

    def get(url):
        calls.append(url)
        return _box()

    js = nhl.fetch_nhl_goalie_status(2026020581, get=get)
    assert js == {"home_goalie": "C. Hellebuyck", "home_status": "confirmed",
                  "away_goalie": "J. Saros", "away_status": "confirmed"}
    assert calls == ["https://api-web.nhle.com/v1/gamecenter/2026020581/boxscore"]
    empty = nhl.fetch_nhl_goalie_status(1, get=lambda u: {"gameState": "FUT"})
    assert empty["home_status"] == empty["away_status"] == "projected"
    assert empty["home_goalie"] is None and empty["away_goalie"] is None


def test_fetch_api_down_returns_unknown():
    def boom(url):
        raise RuntimeError("403")

    js = nhl.fetch_nhl_goalie_status(1, get=boom)
    assert js["home_status"] == js["away_status"] == "unknown"
    assert js["home_goalie"] is None and js["away_goalie"] is None


def test_hook_confirmed_inside_window_only(tmp_path):
    db = _db(tmp_path)
    _seed_form(db)
    seen = []

    def fetch(gid):
        seen.append(gid)
        return {"home_goalie": "C. Hellebuyck", "home_status": "confirmed",
                "away_goalie": "J. Saros", "away_status": "confirmed"}

    assert tf.update_goalie_status(db, _entries(), now=NOW, fetch=fetch) == 2
    assert seen == [2026020581]          # один запрос на матч, не на команду
    h, a = _status(db, HOME), _status(db, AWAY)
    assert h["goalie_status"] == a["goalie_status"] == "confirmed"
    # фамилия совпала с DF — полное имя DF сохранено, MP-поля не тронуты
    assert h["goalie"] == "Connor Hellebuyck" and h["mp_goalie"] == "Jake Allen"
    assert a["goalie"] == "Juuse Saros" and a["mp_goalie"] == "Juuse Saros"
    seen.clear()
    far = (NOW + timedelta(hours=5)).isoformat()
    assert tf.update_goalie_status(db, _entries(far), now=NOW, fetch=fetch) == 0
    assert seen == []                    # вне окна T-2ч запросов нет
    db.close()


def test_hook_api_down_unknown_no_crash(tmp_path):
    db = _db(tmp_path)
    _seed_form(db)

    def boom(gid):
        raise RuntimeError("network down")

    assert tf.update_goalie_status(db, _entries(), now=NOW, fetch=boom) == 2
    assert _status(db, HOME)["goalie_status"] == "unknown"
    assert _status(db, AWAY)["goalie_status"] == "unknown"
    assert _status(db, HOME)["goalie"] == "Connor Hellebuyck"   # имя не стёрто
    db.close()


def test_hook_official_starter_overrides_df_mismatch(tmp_path):
    db = _db(tmp_path)
    _seed_form(db)

    def fetch(gid):
        return {"home_goalie": "J. Allen", "home_status": "confirmed",
                "away_goalie": "J. Saros", "away_status": "confirmed"}

    tf.update_goalie_status(db, _entries(), now=NOW, fetch=fetch)
    h = _status(db, HOME)
    assert h["goalie_status"] == "confirmed" and h["goalie"] == "J. Allen"
    db.close()


def test_report_confirmed_replaces_mp_warning(tmp_path):
    db = _db(tmp_path)
    _seed_form(db)
    db.execute("UPDATE nhl_team_form SET goalie_status='confirmed' WHERE team=?",
               (HOME,))
    db.execute("INSERT INTO betting_journal (ts, event_date, kind, source, home, "
               "away, bet, prob, price, stake, status, result) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (NOW.isoformat(), DAY + "T20:00:00+00:00", "tip", "us", HOME, AWAY,
                "П1", 0.7, 1.9, 0.01, "ok", 1))
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert "Вратарь: Connor Hellebuyck (CONFIRMED)" in text
    assert "⚠️ вратарь" not in text
    db.close()


def test_regression_fill_df_fields_and_status_seed(tmp_path):
    class FakeNhl:
        def range(self, d0, d1):
            return []

    db = _db(tmp_path)
    assert tf.fill(db, _entries(), now=NOW, nhl=FakeNhl(), moneypuck=False) == 2
    h = _status(db, HOME)
    assert h["goalie"] == "Connor Hellebuyck" and h["mp_goalie"] is None
    assert h["goalie_status"] == "projected"      # DF confirmed=0
    later = NOW + timedelta(minutes=1)
    assert tf.fill(db, _entries(confirmed=1), now=later,
                   nhl=FakeNhl(), moneypuck=False) == 2
    h = _status(db, HOME)
    assert h["goalie_status"] == "confirmed"      # DF confirmed=1
    assert h["goalie"] == "Connor Hellebuyck"
    db.close()
