"""Lag-сигналы: кэф Pinnacle (1/fair) сдвинулся ≥0.02 за 15–120 мин
(стык фикс 21:00 МСК → динамик — до 180, логируется), цена Пари прежняя, EV плюс."""
import sqlite3
from datetime import datetime, timedelta, timezone

from footy import pari_lag

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)


def _find(path, now=NOW, **kw):
    return pari_lag.find(path, now=now, **kw)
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
    sig = _find(path)
    assert len(sig) == 1
    s = sig[0]
    assert s["market"] == "ml" and s["gap_min"] == 45
    assert abs(s["shift"] - (1 / 0.52 - 2.0)) < 0.002
    assert s["ev"] > 0.09

    # Пари отреагировала — сигнала нет
    _seed(str(tmp_path / "b.db"), ru1=1.95)
    assert _find(str(tmp_path / "b.db")) == []
    # сдвиг кэфа < 0.02 (fair .505 → 1.980, Δ0.0198)
    _seed(str(tmp_path / "c.db"), fair1=0.505)
    assert _find(str(tmp_path / "c.db")) == []
    # интервал вне окна: 200 мин не ловится даже на стыке, 5 — меньше минимума
    _seed(str(tmp_path / "d.db"), gap_min=200)
    assert _find(str(tmp_path / "d.db")) == []
    _seed(str(tmp_path / "e.db"), gap_min=5)
    assert _find(str(tmp_path / "e.db")) == []
    assert "Lag-сигналов нет" in pari_lag.render([])
    assert "Lag-сигналы" in pari_lag.render(sig)


def test_junction_gap_150_caught_200_not(tmp_path, monkeypatch):
    """Стык фикс(21:00 МСК)→динамик: gap 150 мин ловится и логируется, 200 — нет."""
    monkeypatch.setattr(pari_lag, "LOG", str(tmp_path / "lag.log"))
    monkeypatch.setattr(pari_lag.logger, "handlers", [])
    path = str(tmp_path / "j.db")
    _seed(path, gap_min=150, at0=FIXED_T0)
    sig = _find(path)
    assert len(sig) == 1 and sig[0]["gap_min"] == 150
    log = (tmp_path / "lag.log").read_text()
    assert "lag signal с gap 150 мин (стык фикс/динамик)" in log
    _seed(str(tmp_path / "j2.db"), gap_min=200, at0=FIXED_T0)
    assert _find(str(tmp_path / "j2.db")) == []


def test_junction_fixed21_dyn22_gap60_caught(tmp_path):
    """Пример ТЗ: фикс 21:00 МСК + динамик 22:00 МСК = gap 60 мин — в окне."""
    path = str(tmp_path / "j60.db")
    _seed(path, gap_min=60, at0=FIXED_T0)
    sig = _find(path)
    assert len(sig) == 1 and sig[0]["gap_min"] == 60


def test_start_window_5min_grace_and_started_rows(tmp_path):
    """Окно now−5 мин…now+24 ч: вчера/через 25 ч/начался 1 ч назад → сигналов
    нет; через 2 ч → есть; начался 3 мин назад → есть («начался 3 мин назад»);
    ровно 5 мин → есть, 6 мин → серая строка started() без кэфов/EV."""
    path = str(tmp_path / "past.db")
    _seed(path)                                   # start = NOW + 3 ч
    assert _find(path, now=NOW + timedelta(hours=28)) == []   # вчера
    assert _find(path, now=NOW - timedelta(hours=22)) == []   # через 25 ч
    sig = _find(path)
    assert len(sig) == 1
    assert sig[0]["start"] and sig[0]["start_human"].startswith("матч ")
    assert sig[0]["mins_to_start"] == 180
    assert "старт через 3 ч" in pari_lag.render(sig)
    assert "скоро старт" not in pari_lag.render(sig)
    # начался 3 мин назад — свежий сигнал
    fresh_now = NOW + timedelta(hours=3, minutes=3)
    fresh = _find(path, now=fresh_now)
    assert len(fresh) == 1 and fresh[0]["mins_to_start"] == -3
    assert "начался 3 мин назад" in pari_lag.render(fresh)
    assert pari_lag.started(path, now=fresh_now) == []        # ещё не серая
    # граница 5 мин включительно, 6 мин — уже серая строка
    assert len(_find(path, now=NOW + timedelta(hours=3, minutes=5))) == 1
    assert _find(path, now=NOW + timedelta(hours=3, minutes=6)) == []
    # начался 1 ч назад: сигнала НЕТ, серая строка есть
    live_now = NOW + timedelta(hours=4)
    assert _find(path, now=live_now) == []
    live = pari_lag.started(path, now=live_now)
    assert len(live) == 1 and live[0]["mins_to_start"] == -60
    assert "ev" not in live[0] and "price" not in live[0] and "odds1" not in live[0]
    assert "Матч идёт" in pari_lag.render_started(live)
    assert pari_lag.started(path, now=NOW) == []              # ещё прематч
    assert pari_lag.started(path, now=NOW + timedelta(hours=6)) == []  # > 2 ч
    sig2 = _find(path, now=NOW + timedelta(hours=2, minutes=40))
    assert len(sig2) == 1 and sig2[0]["mins_to_start"] == 20
    assert "⏰ скоро старт (через 20 мин)" in pari_lag.render(sig2)
    db = sqlite3.connect(path)          # второй рынок того же матча — не дубль
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'totals', 'over', '5.5', .50, 2.0, 2.10)")
    db.execute("INSERT INTO nhl_lines VALUES (2, 7, 'totals', 'over', '5.5', .52, 1.92, 2.10)")
    db.commit()
    db.close()
    assert len(pari_lag.started(path, now=live_now)) == 1
    assert "нет сегодня" in pari_lag.render([])
    assert "прематч" in pari_lag.render([])
    assert pari_lag.render_started([]) == ""


def test_scan_multiple_pairs_window_not_clobbered(tmp_path):
    """Регрессия: окно матча (hi) не перезаписывалось окном gap'а между
    парами — второй матч в том же скане тоже проходит фильтр окна."""
    path = str(tmp_path / "multi.db")
    _seed(path)
    db = sqlite3.connect(path)
    start = (NOW + timedelta(hours=3)).isoformat()
    t0 = (NOW - timedelta(minutes=60)).isoformat()
    db.execute("INSERT INTO nhl_snapshots VALUES (3, ?, 8, 'H2', 'A2', ?)", (t0, start))
    db.execute("INSERT INTO nhl_snapshots VALUES (4, ?, 8, 'H2', 'A2', ?)",
               (NOW.isoformat(), start))
    db.execute("INSERT INTO nhl_lines VALUES (3, 8, 'ml', 'home', '', .50, 2.0, 2.10)")
    db.execute("INSERT INTO nhl_lines VALUES (4, 8, 'ml', 'home', '', .52, 1.92, 2.10)")
    db.commit()
    db.close()
    assert len(_find(path)) == 2


def test_dashboard_and_report_wiring_prematch_split(tmp_path):
    """UI: зелёный «Старт через X мин» для прематча, серая некликабельная
    строка «Матч идёт» для начавшихся; payload lag_started без EV."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "footy" / "static" / "dashboard.html").read_text(encoding="utf-8")
    assert "d.lag_started" in html and "Старт через" in html
    assert "Матч идёт" in html and 'badge shadow' in html
    dash = (root / "footy" / "dashboard.py").read_text(encoding="utf-8")
    assert 'out["lag_started"]' in dash
    from footy import settle_loop
    rep = {"date": "2026-12-18", "lag": [], "lag_started": [
        {"home": "H", "away": "A", "sport": "hockey", "mins_to_start": -45}],
        "summary": {"n": 0, "won": 0, "lost": 0, "void": 0, "pending": 0,
                    "winrate": None, "profit": 0.0, "avg_clv": None, "clv_n": 0,
                    "needs_manual": 0},
        "top_missed": [], "top_won": [], "real": []}
    text = settle_loop.render_report(rep)
    assert "Матч идёт" in text and "45 мин после старта" in text


def test_dynamic_dynamic_window_stays_120(tmp_path, monkeypatch):
    """Два динамика: gap 150 НЕ ловится (окно 120), gap 100 — ловится без лога стыка."""
    monkeypatch.setattr(pari_lag, "LOG", str(tmp_path / "lag.log"))
    monkeypatch.setattr(pari_lag.logger, "handlers", [])
    _seed(str(tmp_path / "dd.db"), gap_min=150, at0=DYN_T0)
    assert _find(str(tmp_path / "dd.db")) == []
    _seed(str(tmp_path / "dd2.db"), gap_min=100, at0=DYN_T0)
    sig = _find(str(tmp_path / "dd2.db"))
    assert len(sig) == 1 and sig[0]["gap_min"] == 100
    assert not (tmp_path / "lag.log").exists() or \
        "стык фикс/динамик" not in (tmp_path / "lag.log").read_text()
