"""WAL self-lock (найден 18.12 по стеку faulthandler): journal.record коммитил
только в конце, а analyze открывает второе пишущее соединение (get_blend) —
незакоммиченная транзакция первого блокировала второе на 30 с за матч.
Фиксы: коммит после каждого матча + сид calibration без записи в steady-state."""
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from footy import calibration as cal, journal

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def test_connect_no_write_when_seeded(tmp_path):
    """calibration.connect в steady-state не берёт WAL write-lock:
    чужая незакоммиченная транзакция не должна его блокировать."""
    path = str(tmp_path / "w.db")
    cal.connect(path).close()
    holder = sqlite3.connect(path, timeout=1)
    holder.execute("CREATE TABLE IF NOT EXISTS probe (k TEXT)")
    holder.execute("INSERT INTO probe VALUES ('hold')")  # без commit
    try:
        db = cal.connect(path)          # не должно упасть/ждать write-lock
        assert cal.get_blend("NHL", db) == 0.7
        db.close()
    finally:
        holder.rollback()
        holder.close()


def test_journal_record_commits_per_match(tmp_path, monkeypatch):
    """Второй писатель внутри analyze_fixture не блокируется снимком
    предыдущего матча: record коммитит после каждого матча."""
    path = str(tmp_path / "r.db")
    db = journal.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS probe (k TEXT, v TEXT)")
    db.commit()
    start = (NOW + timedelta(hours=5)).isoformat()
    fixtures = [SimpleNamespace(home=f"H{i}", away=f"A{i}", utc=start) for i in (1, 2)]

    class Svc:
        def upcoming(self, comp, days=2):
            return fixtures

        def analyze_fixture(self, f):
            # второе пишущее соединение (как get_blend/calibration.connect)
            other = sqlite3.connect(path, timeout=1)
            other.execute("INSERT INTO probe VALUES (?, '1')", (f.home,))
            other.commit()
            other.close()
            return {}

        def odds_map(self, comp):
            return {}

    monkeypatch.setattr(journal, "_save_snapshot",
                        lambda db, d, f, now: db.execute(
                            "INSERT INTO probe VALUES (?, 'snap')", (f.home,)))
    n = journal.record(Svc(), db, competitions=["PL"], now=NOW)
    assert n == 2
    rows = db.execute("SELECT k FROM probe WHERE v='snap' ORDER BY k").fetchall()
    assert [r["k"] for r in rows] == ["H1", "H2"]
    db.close()
