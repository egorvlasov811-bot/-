"""Спека 24.12 (когерентный фикс NBA settle): close_price из us_odds (последняя
до старта) + fallback nba_results; grade ставит settled_at (status-метка PLAY
сохраняется — это метка контура, не settle-состояние); миграция backfill_nba_close
проставляет close/settled_at старым NBA-picks. NHL/football не затронуты."""
from datetime import datetime, timedelta, timezone

import pytest

from footy import advice_journal as aj, basketball_journal as bj, picks, us_odds

NOW = datetime.now(timezone.utc)
KO = (NOW - timedelta(hours=3)).isoformat()
START = (NOW - timedelta(hours=3)).isoformat()


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "ns.db"))
    db.executescript(us_odds.SCHEMA)
    db.executescript(bj.SCHEMA)
    db.execute("INSERT OR REPLACE INTO us_odds (sport, home, away, start, market, "
               "side, point, book, price, taken_at) "
               "VALUES ('nba','H','A',?,'totals','over','220.5','draftkings',1.9,?)",
               (START, (NOW - timedelta(hours=4)).isoformat()))
    db.commit()
    return db


def _pick(db, result=None):
    cur = db.execute(
        "INSERT INTO picks (created_at, source, sport, home, away, bet, grp, prob, "
        "price, kickoff, status, result) "
        "VALUES (?, 'paper', 'basketball', 'H', 'A', 'ТБ 220.5', 'totals', 0.6, "
        "1.85, ?, 'PLAY', ?)", (NOW.isoformat(), KO, result))
    db.commit()
    return cur.lastrowid


def test_grade_sets_close_price_from_us_odds(tmp_path, monkeypatch):
    db = _db(tmp_path)
    pid = _pick(db)
    monkeypatch.setattr(picks, "_find_us",
                        lambda res, sport, h, a, ko: {"hg": 100, "ag": 90})
    picks.grade(db, res=object(), now=NOW)
    r = db.execute("SELECT result, close_price FROM picks WHERE id=?", (pid,)).fetchone()
    assert r["result"] == 0                 # ТБ 220.5 при 190 очках — мимо
    assert r["close_price"] == pytest.approx(1.9)


def test_grade_sets_settled_at_keeps_status_label(tmp_path, monkeypatch):
    db = _db(tmp_path)
    pid = _pick(db)
    monkeypatch.setattr(picks, "_find_us",
                        lambda res, sport, h, a, ko: {"hg": 100, "ag": 90})
    picks.grade(db, res=object(), now=NOW)
    r = db.execute("SELECT settled_at, status FROM picks WHERE id=?", (pid,)).fetchone()
    assert r["settled_at"]                  # settle-маркер проставлен
    assert r["status"] == "PLAY"            # метка контура не ломается


def test_backfill_migration_fills_close_and_settled(tmp_path):
    db = _db(tmp_path)
    pid = _pick(db, result=1)               # старый pick: результат есть, close нет
    assert db.execute("SELECT close_price, settled_at FROM picks WHERE id=?",
                      (pid,)).fetchone()["close_price"] is None
    n = picks.backfill_nba_close(db)
    assert n == 1
    r = db.execute("SELECT close_price, settled_at FROM picks WHERE id=?",
                   (pid,)).fetchone()
    assert r["close_price"] == pytest.approx(1.9)
    assert r["settled_at"]
    assert picks.backfill_nba_close(db) == 0   # идемпотентно
