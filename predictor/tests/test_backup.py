import os
import sqlite3
from datetime import datetime, timedelta, timezone

from footy import backup

KEY = "k" * 32


def _db(path, n=5):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE picks (id INTEGER PRIMARY KEY, bet TEXT)")
    db.execute("CREATE TABLE coupons (id INTEGER PRIMARY KEY)")
    db.executemany("INSERT INTO picks (bet) VALUES (?)", [("ТБ 2.5",)] * n)
    db.commit()
    db.close()


def test_make_verify_roundtrip(tmp_path):
    live = str(tmp_path / "footy.db")
    _db(live)
    out = backup.make(live, str(tmp_path / "b"), KEY)
    assert out.endswith(".db.gz.enc")
    assert b"SQLite" not in open(out, "rb").read()          # зашифровано
    res = backup.verify(out, KEY, live)
    assert res["ok"] and res["counts"]["picks"] == 5
    bad = backup.verify(out, "wrong" * 8, live)
    assert not bad["ok"]


def test_verify_flags_empty_copy(tmp_path):
    empty = str(tmp_path / "e.db")
    _db(empty, n=0)
    live = str(tmp_path / "footy.db")
    _db(live, n=500)
    out = backup.make(empty, str(tmp_path / "b"), KEY)
    res = backup.verify(out, KEY, live)
    assert not res["ok"]


def test_prune_keeps_daily_and_weekly(tmp_path):
    d0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(80):
        open(tmp_path / f"footy-{d0 + timedelta(days=i):%Y%m%d}-0530.db.gz.enc", "w").close()
    gone = backup.prune(str(tmp_path), keep_daily=30, keep_weekly=12)
    left = sorted(os.listdir(tmp_path))
    assert len(left) == 80 - len(gone)
    assert "footy-20260321-0530.db.gz.enc" in left           # последний день
    assert 30 < len(left) <= 42
