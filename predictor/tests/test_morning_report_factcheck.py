"""🔍 Факт-чек матчей в отчёте (спека 21.12): последняя строка nhl_team_form
по home/away — ⚠️ B2B (b2b=1), ✈️ travel {km}км (>1000), ⚠️ вратарь при
goalie≠mp_goalie, 🛑 серия ≥3; 🏥 травмы звёзд (is_star=1). Только
отображение: EV/prob и summary отчёта не меняются от наличия фич."""
from datetime import datetime, timezone

from footy import advice_journal as aj, hockey_factors as hf
from footy import hockey_journal as hj, settle_loop, team_form as tf

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"
HOME, AWAY = "Boston Bruins", "Toronto Maple Leafs"


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "facts.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(tf.SCHEMA)
    hf.connect(db)   # схема + миграция колонок автопарсера (source/taken_at)
    db.execute("INSERT INTO betting_journal (ts, event_date, kind, source, home, "
               "away, bet, prob, price, stake, status, result) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (NOW.isoformat(), DAY + "T20:00:00+00:00", "tip", "us", HOME, AWAY,
                "П1", 0.7, 1.9, 0.01, "ok", 1))
    db.commit()
    return db


def _form(db, team, **kw):
    cols = {"b2b_flag": 0, "travel_km": 0, "goalie": "G. Starter",
            "mp_goalie": "G. Starter", "losing_streak": 0}
    cols.update(kw)
    db.execute("INSERT INTO nhl_team_form (team, taken_at, b2b_flag, travel_km, "
               "goalie, mp_goalie, losing_streak) VALUES (?,?,?,?,?,?,?)",
               (team, "2026-12-20T18:00:00+00:00", cols["b2b_flag"],
                cols["travel_km"], cols["goalie"], cols["mp_goalie"],
                cols["losing_streak"]))


def test_factcheck_flags(tmp_path):
    db = _db(tmp_path)
    _form(db, HOME, b2b_flag=1, travel_km=1500)
    _form(db, AWAY, goalie="A. Backup", mp_goalie="G. Starter", losing_streak=3)
    db.execute("INSERT INTO nhl_injuries (team, player, status, is_star, taken_at) "
               "VALUES (?,?,?,?,?)",
               (AWAY, "Star Player", "Out", 1, "2026-12-20T18:00:00+00:00"))
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert "🔍 Факт-чек" in text
    assert "⚠️ B2B" in text and "✈️ travel 1500км" in text
    assert "⚠️ вратарь: A. Backup (MP: G. Starter)" in text
    assert "🛑 серия 3 поражений" in text
    assert "🏥 Star Player (Out)" in text
    db.close()


def test_clean_teams_no_block_and_prob_untouched(tmp_path):
    db = _db(tmp_path)
    before = settle_loop.morning_report(db, date=DAY, now=NOW)
    _form(db, HOME)
    _form(db, AWAY)
    db.commit()
    after = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert after["facts"] == []
    assert "🔍 Факт-чек" not in settle_loop.render_report(after)
    # отображение не меняет расчёт: summary и prob совета идентичны
    assert after["summary"] == before["summary"]
    assert after["top_won"][0]["prob"] == before["top_won"][0]["prob"] == 0.7
    db.close()
