"""Авто-дата morning-report (спека 22.12): до 12:00 МСК — вчерашний день
(ночные матчи), после — сегодняшний (дневные); явный --date приоритетнее.
Evening-settle остаётся на «всегда вчера» (_target_day)."""
from datetime import datetime, timedelta, timezone

from footy import advice_journal as aj, settle_loop


def _db(tmp_path):
    return aj.connect(str(tmp_path / "ad.db"))


def _at(msk_hour, day="2026-12-22"):
    return datetime.fromisoformat(f"{day}T{msk_hour:02d}:00:00+03:00")


def test_morning_msk_uses_yesterday(tmp_path):
    db = _db(tmp_path)
    rep = settle_loop.morning_report(db, now=_at(9))
    assert rep["date"] == "2026-12-21" and rep["is_today"] is False
    assert "Вчерашний отчёт — 2026-12-21" in settle_loop.render_report(rep)
    db.close()


def test_afternoon_msk_uses_today(tmp_path):
    db = _db(tmp_path)
    rep = settle_loop.morning_report(db, now=_at(15))
    assert rep["date"] == "2026-12-22" and rep["is_today"] is True
    assert "Отчёт за день — 2026-12-22" in settle_loop.render_report(rep)
    db.close()


def test_boundary_noon_and_explicit_date(tmp_path):
    db = _db(tmp_path)
    assert settle_loop.morning_report(db, now=_at(12))["date"] == "2026-12-22"
    assert settle_loop.morning_report(db, now=_at(11, "2026-12-22"))["date"] == \
        "2026-12-21"
    rep = settle_loop.morning_report(db, date="2026-12-19", now=_at(15))
    assert rep["date"] == "2026-12-19" and rep["is_today"] is False
    db.close()


def test_evening_settle_still_yesterday(tmp_path):
    db = _db(tmp_path)
    now = _at(15)
    assert settle_loop._target_day(None, now) == "2026-12-21"
    assert settle_loop._report_day(None, now) == "2026-12-22"
    db.close()
