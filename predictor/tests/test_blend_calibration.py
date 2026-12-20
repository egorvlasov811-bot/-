"""Адаптивный blend по rolling CLV (18.12): хранение в calibration_params,
обновление в settle, слой поверх мнения модели (рынок — Shin), отображение.
Знак формулы: blend_new = blend_old + LR·clv_mean (CLV<0 снижает вес модели) —
как в тестах 11/12 спеки; строка формулы в спеке имела обратный знак."""
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from footy import calibration as cal
from footy import dashboard, settle_loop

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def _raw_db(tmp_path):
    """Таблица без миграции/сида: get_blend обязан вернуть дефолт 1.0
    (19.12: нет данных = чистая модель, было 0.5)."""
    db = sqlite3.connect(str(tmp_path / "raw.db"))
    db.row_factory = sqlite3.Row
    db.executescript(cal.SCHEMA)
    return db


def test_default_blend_empty_table(tmp_path):
    db = _raw_db(tmp_path)
    assert cal.get_blend("hockey", db) == 1.0
    assert cal.get_blend("NBA", db) == 1.0
    assert cal.get_blend("football", db) == 1.0


def test_negative_clv_lowers_blend(tmp_path):
    db = _raw_db(tmp_path)
    rep = cal.update_calibration("NHL", [-0.05] * 15, db=db, now=NOW)
    want = cal.blend_from_data(0.7, -0.05, 15)   # детерминированно от данных
    assert rep["updated"] and abs(rep["new"] - want) < 1e-9
    assert want < 0.7                            # минус CLV снижает вес модели
    assert abs(cal.get_blend("nhl", db) - want) < 1e-9


def test_positive_clv_raises_blend(tmp_path):
    """Вес — функция (seed, clv_mean, n): плюс CLV даёт больший вес, чем минус."""
    db = _raw_db(tmp_path)
    rep = cal.update_calibration("NBA", [0.10] * 15, db=db, now=NOW)
    want = cal.blend_from_data(1.0, 0.10, 15)
    assert rep["updated"] and abs(rep["new"] - want) < 1e-9
    assert want > cal.blend_from_data(1.0, -0.10, 15)


def test_clamp_extreme_clv(tmp_path):
    db = _raw_db(tmp_path)
    lo = cal.update_calibration("NHL", [-50.0] * 15, db=db, now=NOW)["new"]
    hi = cal.update_calibration("NBA", [50.0] * 15, db=db, now=NOW)["new"]
    assert cal.BLEND_RANGE[0] <= lo < 0.7
    assert cal.BLEND_RANGE[0] <= hi <= cal.BLEND_RANGE[1]
    assert hi > cal.blend_from_data(1.0, -50.0, 15)


def test_seed_no_collapse_first_update(tmp_path):
    """Сид 0.7 (20.12) + CLV −0.04 (n=15): доверие n/(n+30) тянет к сиду —
    первое обновление не схлопывает вес к BLEND_MIN."""
    db = cal.connect(str(tmp_path / "seed2.db"))
    assert cal.get_blend("NHL", db) == 0.7
    rep = cal.update_calibration("NHL", [-0.04] * 15, db=db, now=NOW)
    want = cal.blend_from_data(0.7, -0.04, 15)
    assert rep["updated"] and abs(rep["new"] - want) < 1e-9
    assert cal.BLEND_MIN < want < 0.7
    assert abs(cal.get_blend("NHL", db) - want) < 1e-9


def test_blend_idempotent_and_grows_to_one_not_above(tmp_path):
    """Повторные обновления на тех же данных дают тот же вес (нет дрейфа);
    большой плюс CLV при большом n ведёт к 1.0 и не выше."""
    db = _raw_db(tmp_path)
    first = cal.update_calibration("NBA", [0.10] * 15, db=db, now=NOW)["new"]
    for _ in range(60):
        rep = cal.update_calibration("NBA", [0.10] * 15, db=db, now=NOW)
        assert rep["new"] == first and rep["new"] <= 1.0
    big = cal.update_calibration("NBA", [5.0] * 3000, db=db, now=NOW)["new"]
    assert 0.99 < big <= 1.0


def test_env_bounds(tmp_path, monkeypatch):
    import importlib
    monkeypatch.setenv("FOOTY_BLEND_MAX", "0.8")
    monkeypatch.setenv("FOOTY_BLEND_MIN", "0.4")
    importlib.reload(cal)
    try:
        assert cal.BLEND_RANGE == (0.4, 0.8)
        db = _raw_db(tmp_path)
        hi = cal.update_calibration("NHL", [50.0] * 15, db=db, now=NOW)["new"]
        lo = cal.update_calibration("NHL", [-50.0] * 15, db=db, now=NOW)["new"]
        assert 0.4 <= lo < hi <= 0.8
    finally:
        monkeypatch.delenv("FOOTY_BLEND_MAX")
        monkeypatch.delenv("FOOTY_BLEND_MIN")
        importlib.reload(cal)


def test_small_n_no_update(tmp_path):
    db = _raw_db(tmp_path)
    rep = cal.update_calibration("NHL", [-0.05] * 5, db=db, now=NOW)
    assert not rep["updated"] and "мало данных" in rep["reason"]
    assert cal.get_blend("NHL", db) == 1.0


def test_seed_preserves_current_weights(tmp_path):
    db = cal.connect(str(tmp_path / "seed.db"))
    assert cal.get_blend("NHL", db) == 0.7     # 20.12: снижен с 1.0 (модель не калибрована)
    assert cal.get_blend("NBA", db) == 1.0
    assert abs(cal.get_blend("football", db) - 0.1) < 1e-9   # MARKET_WEIGHT 0.9


def test_platt_fit_preserves_blend(tmp_path):
    """INSERT OR REPLACE в fit сбросил бы blend — upsert обязан его сохранить."""
    from footy import real_bets as rb
    db = cal.connect(str(tmp_path / "fit.db"))
    db.executescript(rb.SCHEMA)
    cal.update_calibration("NHL", [-0.05] * 15, db=db, now=NOW)
    day = (NOW - timedelta(days=2)).date().isoformat()
    for i in range(50):
        bid = rb.add_bet(db, date=day, sport="nhl", match=f"H{i} vs A{i}",
                         market="ml", side="home", point="", stake_pct=0.005,
                         odds=1.9, fair_prob=0.60 + (i % 5) * 0.02)
        rb.settle_bet(db, bid, "lost" if i % 2 else "won", closing=2.0)
    before = cal.get_blend("NHL", db)
    cal.fit(db, "NHL", now=NOW)
    assert cal.get_blend("NHL", db) == before


def test_blend_hockey_mixes_model_only(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "1")
    db = cal.connect(str(tmp_path / "h.db"))
    cal.update_calibration("NHL", [-0.05] * 15, db=db, now=NOW)
    db.execute("UPDATE calibration_params SET blend=0.495 WHERE sport='NHL' "
               "AND market IS NULL AND side IS NULL")
    db.commit()                                   # выученный вес внутри коридора
    monkeypatch.setattr(cal, "connect", lambda path=None: db)
    v = SimpleNamespace(model={"ml_home": 0.8, "ml_away": 0.2, "over_5.5": 0.7},
                        bets=[SimpleNamespace(model=0.8, prob=0.6, key=("ml", "home")),
                              SimpleNamespace(model=0.7, prob=0.5,
                                              key=("totals", "over", "5.5")),
                              SimpleNamespace(model=None, prob=0.5, key=("ml", "away"))])
    cal.blend_hockey(v)
    w = 0.495
    assert abs(v.bets[0].model - (w * 0.8 + (1 - w) * 0.6)) < 1e-9
    assert abs(v.model["ml_home"] - v.bets[0].model) < 1e-9
    assert abs(v.model["over_5.5"] - (w * 0.7 + (1 - w) * 0.5)) < 1e-9
    assert v.bets[0].prob == 0.6 and v.bets[1].prob == 0.5   # Shin-линия не тронута
    db.execute("UPDATE calibration_params SET blend=1.0 WHERE sport='NHL' "
               "AND market IS NULL AND side IS NULL")
    db.commit()
    v2 = SimpleNamespace(model={"ml_home": 0.8},
                         bets=[SimpleNamespace(model=0.8, prob=0.6, key=("ml", "home"))])
    cal.blend_hockey(v2)
    assert v2.bets[0].model == 0.8                            # w=1.0 — no-op


def test_blend_basketball_recomputes_margin(tmp_path, monkeypatch):
    from statistics import NormalDist
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "1")
    db = cal.connect(str(tmp_path / "b.db"))
    cal.update_calibration("NBA", [-0.05] * 15, db=db, now=NOW)
    db.execute("UPDATE calibration_params SET blend=0.495 WHERE sport='NBA' "
               "AND market IS NULL AND side IS NULL")
    db.commit()
    monkeypatch.setattr(cal, "connect", lambda path=None: db)
    v = SimpleNamespace(model={"p_home": 0.8, "sigma": 10.0, "margin": 8.4},
                        line={"ml": {"home": 0.6, "away": 0.4}})
    cal.blend_basketball(v)
    p = 0.495 * 0.8 + 0.505 * 0.6
    assert abs(v.model["p_home"] - p) < 1e-9
    assert abs(v.model["margin"] - 10.0 * NormalDist().inv_cdf(p)) < 1e-9


def test_settle_updates_blend_from_rolling_clv(tmp_path):
    from footy import advice_journal as aj, real_bets as rb
    db = aj.connect(str(tmp_path / "s.db"))
    db.executescript(rb.SCHEMA)
    day = (NOW - timedelta(days=1)).date().isoformat()
    for i in range(12):
        bid = rb.add_bet(db, date=day, sport="nhl", match=f"H{i} vs A{i}",
                         market="ml", side="home", point="", stake_pct=0.005,
                         odds=1.9, fair_prob=0.6)
        rb.settle_bet(db, bid, "won", closing=2.0)   # CLV −5%
    out = settle_loop.evening_settle(db, now=NOW)
    nhl = next(r for r in out["blend_updates"]
               if r["sport"] == "NHL" and r["market"] is None)
    assert nhl["updated"] and nhl["n"] == 12
    # свежая база: _ensure сидит NHL 0.7 (20.12) → детерминированно от данных
    assert abs(nhl["new"] - cal.blend_from_data(0.7, -0.05, 12)) < 1e-9
    spec = next(r for r in out["blend_updates"]
                if r["sport"] == "NHL" and r["market"] == "ml")
    assert spec["side"] == "home" and spec["updated"] and spec["n"] == 12
    assert all(not r["updated"] for r in out["blend_updates"] if r["sport"] != "NHL")


def test_dashboard_and_report_display(tmp_path):
    db = cal.connect(str(tmp_path / "d.db"))
    cal.update_calibration("NHL", [-0.05] * 15, db=db, now=NOW)
    db.execute("UPDATE calibration_params SET blend=0.495 WHERE sport='NHL' "
               "AND market IS NULL AND side IS NULL")
    db.commit()
    d = dashboard.collect(str(tmp_path / "d.db"))
    row = next(r for r in d["blend_calibration"] if r["sport"] == "NHL")
    assert abs(row["blend"] - 0.495) < 1e-9 and row["n"] == 15
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "🎯 Калибровка модели" in html and "blend_calibration" in html
    rep = {"date": "2026-12-17", "blend": cal.blend_board(db),
           "summary": {"n": 0, "won": 0, "lost": 0, "void": 0, "pending": 0,
                       "winrate": None, "profit": 0.0, "avg_clv": None,
                       "clv_n": 0, "needs_manual": 0},
           "top_missed": [], "top_won": [], "real": []}
    text = settle_loop.render_report(rep)
    assert "NHL blend: 0.49 (CLV -5.0%, n=15)" in text
