"""🛑 Антилист лайва в отчётах (21.12): статический справочный блок из
4 правил (P3 ведёт 1 → ИТБ 0.5 43% СТОП; P2 ведёт 2+ → 61% не брать;
камбэк 39% не брать; фаворит 1.81+ в гору 28% антилист). Только
отображение — прематч-контур лайв-состояний не видит, гейтов нет."""
from datetime import datetime, timezone

from footy import advice_journal as aj, settle_loop, web

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"


def test_antilist_in_morning_and_evening(tmp_path):
    db = aj.connect(str(tmp_path / "anti.db"))
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert len(rep["antilist"]) == 4
    text = settle_loop.render_report(rep)
    assert "🛑 Антилист лайва" in text
    assert "P3: фаворит ведёт в 1 шайбу дома → ИТБ 0.5 фаворита — 43% (n=23) — СТОП" in text
    assert "камбэк" in text.lower() and "39% (n=124)" in text
    assert "Фаворит 1.81+ в гору — победа 28% — антилист" in text
    ev = settle_loop.evening_settle(db, date=DAY, now=NOW)
    assert ev["antilist"] == settle_loop.LIVE_ANTILIST
    assert "🛑 Антилист лайва" in "\n".join(settle_loop.render_extras(ev))
    db.close()


def test_antilist_static_no_db_needed(tmp_path):
    db = aj.connect(str(tmp_path / "empty.db"))
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert "🛑 Антилист лайва" in settle_loop.render_report(rep)
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "антилист лайва (справочно, не гейт)" in html
    assert "rep.antilist" in html
    db.close()
