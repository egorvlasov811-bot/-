"""Lag-сигналы: кэф Pinnacle (1/fair) сдвинулся ≥0.02 за 15–120 мин
(стык фикс 21:00 МСК → динамик — до 180, логируется), цена Пари прежняя, EV плюс."""
import sqlite3
from datetime import datetime, timedelta, timezone

from footy import pari_lag

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)
FIXED_T0 = datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc)   # 21:00 МСК
DYN_T0 = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc)     # 20:00 МСК


def _seed(path, gap_min=45, fair1=0.52, ru1=2.10, at0=None):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT);
    CREATE TABLE nhl_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT,
      side TEXT, point TEXT, fair REAL, best REAL, ru REAL);
    """)
    t0 = at0 or (NOW - timedelta(minutes=gap_min + 15))
    t1 = t0 + timedelta(minutes=gap_min)
    start = (NOW + timedelta(hours=3)).isoformat()
    db.execute("INSERT INTO nhl_snapshots VALUES (1, ?, 7, 'H', 'A', ?)",
               (t0.isoformat(), start))
    db.execute("INSERT INTO nhl_snapshots VALUES (2, ?, 7, 'H', 'A', ?)",
               (t1.isoformat(), start))
    # fair .50 → кэф 2.00; fair1 .52 → кэф 1.923 (сдвиг −0.077 ≥ 0.02)
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .50, 2.0, 2.10)")
    db.execute("INSERT INTO nhl_lines VALUES (2, 7, 'ml', 'home', '', ?, 1.92, ?)",
               (fair1, ru1))
    db.commit()
    db.close()


def test_lag_signal_and_filters(tmp_path):
    path = str(tmp_path / "lag.db")
    _seed(path)
    sig = pari_lag.find(path)
    assert len(sig) == 1
    s = sig[0]
    assert s["market"] == "ml" and s["gap_min"] == 45
    assert abs(s["shift"] - (1 / 0.52 - 2.0)) < 0.002
    assert s["ev"] > 0.09

    # Пари отреагировала — сигнала нет
    _seed(str(tmp_path / "b.db"), ru1=1.95)
    assert pari_lag.find(str(tmp_path / "b.db")) == []
    # сдвиг кэфа < 0.02 (fair .505 → 1.980, Δ0.0198)
    _seed(str(tmp_path / "c.db"), fair1=0.505)
    assert pari_lag.find(str(tmp_path / "c.db")) == []
    # интервал вне окна: 200 мин не ловится даже на стыке, 5 — меньше минимума
    _seed(str(tmp_path / "d.db"), gap_min=200)
    assert pari_lag.find(str(tmp_path / "d.db")) == []
    _seed(str(tmp_path / "e.db"), gap_min=5)
    assert pari_lag.find(str(tmp_path / "e.db")) == []
    assert "Lag-сигналов нет" in pari_lag.render([])
    assert "Lag-сигналы" in pari_lag.render(sig)


def test_junction_gap_150_caught_200_not(tmp_path, monkeypatch):
    """Стык фикс(21:00 МСК)→динамик: gap 150 мин ловится и логируется, 200 — нет."""
    monkeypatch.setattr(pari_lag, "LOG", str(tmp_path / "lag.log"))
    monkeypatch.setattr(pari_lag.logger, "handlers", [])
    path = str(tmp_path / "j.db")
    _seed(path, gap_min=150, at0=FIXED_T0)
    sig = pari_lag.find(path)
    assert len(sig) == 1 and sig[0]["gap_min"] == 150
    log = (tmp_path / "lag.log").read_text()
    assert "lag signal с gap 150 мин (стык фикс/динамик)" in log
    _seed(str(tmp_path / "j2.db"), gap_min=200, at0=FIXED_T0)
    assert pari_lag.find(str(tmp_path / "j2.db")) == []


def test_junction_fixed21_dyn22_gap60_caught(tmp_path):
    """Пример ТЗ: фикс 21:00 МСК + динамик 22:00 МСК = gap 60 мин — в окне."""
    path = str(tmp_path / "j60.db")
    _seed(path, gap_min=60, at0=FIXED_T0)
    sig = pari_lag.find(path)
    assert len(sig) == 1 and sig[0]["gap_min"] == 60


def test_dynamic_dynamic_window_stays_120(tmp_path, monkeypatch):
    """Два динамика: gap 150 НЕ ловится (окно 120), gap 100 — ловится без лога стыка."""
    monkeypatch.setattr(pari_lag, "LOG", str(tmp_path / "lag.log"))
    monkeypatch.setattr(pari_lag.logger, "handlers", [])
    _seed(str(tmp_path / "dd.db"), gap_min=150, at0=DYN_T0)
    assert pari_lag.find(str(tmp_path / "dd.db")) == []
    _seed(str(tmp_path / "dd2.db"), gap_min=100, at0=DYN_T0)
    sig = pari_lag.find(str(tmp_path / "dd2.db"))
    assert len(sig) == 1 and sig[0]["gap_min"] == 100
    assert not (tmp_path / "lag.log").exists() or \
        "стык фикс/динамик" not in (tmp_path / "lag.log").read_text()
