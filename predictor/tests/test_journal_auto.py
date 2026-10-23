from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from footy import journal


def _d():
    return {"1x2": {"home": 0.5, "draw": 0.25, "away": 0.25}, "model_1x2": {"home": 0.5, "draw": 0.25, "away": 0.25},
            "totals": {"2.5": {"over": 0.5}}, "lambda": {"home": 1.5, "away": 1.0},
            "fair_odds": {"1x2": {"home": 2.0, "draw": 4.0, "away": 4.0}}, "basis": "market"}


def test_snapshot_once_per_hour(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_JOURNAL_AUTO", "1")
    db = journal.connect(str(tmp_path / "j.db"))
    f = SimpleNamespace(id=7, competition="EL", home="A", away="B", utc="2026-10-24T18:00:00Z")
    t = datetime(2026, 10, 24, 9, tzinfo=timezone.utc)
    assert journal.snapshot_once(_d(), f, db, t)
    assert not journal.snapshot_once(_d(), f, db, t + timedelta(minutes=30))
    assert journal.snapshot_once(_d(), f, db, t + timedelta(minutes=61))


def test_results_fallback_by_names(tmp_path, monkeypatch):
    db = journal.connect(str(tmp_path / "j.db"))
    f = SimpleNamespace(id=9, competition="EL", home="Sturm Graz", away="Marseille",
                        utc="2026-10-22T16:45:00Z")
    journal._save_snapshot(db, _d(), f, datetime(2026, 10, 22, 9, tzinfo=timezone.utc))
    monkeypatch.setattr(journal, "_score_by_names", lambda r: {"hg": 1, "ag": 0})
    svc = SimpleNamespace(provider=SimpleNamespace(competition_matches=lambda **k: []))
    assert journal.update_results(svc, db, datetime(2026, 10, 23, tzinfo=timezone.utc)) == 1
    assert tuple(db.execute("SELECT hg, ag FROM results WHERE fixture_id=9").fetchone()) == (1, 0)
