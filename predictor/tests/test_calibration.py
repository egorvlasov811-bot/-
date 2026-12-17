"""Адаптивная калибровка: Platt по real_bets, защиты от малой выборки,
применение к модельным вероятностям (линия Pinnacle не трогается)."""
import types
from datetime import datetime, timezone

from footy import calibration as cal, cli, journal, real_bets as rb

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _bets(db, n, wins, sport="NHL", market="totals", odds=1.6, closing=1.7,
          prob=0.6):
    day = NOW.date().isoformat()
    for i in range(n):
        bid = rb.add_bet(db, date=day, sport=sport, match=f"H{i} vs A{i}",
                         market=market, side="over", point="5.5", stake_pct=0.005,
                         odds=odds, fair_prob=prob, actual_result="open", now=NOW)
        rb.settle_bet(db, bid, "won" if i < wins else "lost", closing=closing, now=NOW)


def test_fit_needs_min_n_and_negative_clv(tmp_path):
    db = cal.connect(str(tmp_path / "c.db"))
    _bets(db, 10, 6)
    rep = cal.fit(db, "NHL", now=NOW)
    assert not rep["fitted"] and "недостаточно данных" in rep["reason"]
    _bets(db, 50, 30, closing=1.5)      # ещё 50, CLV положительный (1.6/1.5)
    rep = cal.fit(db, "NHL", now=NOW)
    assert not rep["fitted"] and "отрицательным CLV" in rep["reason"]


def test_fit_overconfident_lowers_model_probs(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "1")
    db = cal.connect(str(tmp_path / "c.db"))
    _bets(db, 60, 34, prob=0.6)         # модель 60%, факт 57%, CLV −5.9%
    rep = cal.fit(db, "NHL", now=NOW)
    assert rep["fitted"] and rep["a"] > 0 and rep["max_shift_pp"] <= 5.0
    assert cal.platt(0.6, rep["a"], rep["b"]) < 0.6
    assert cal.adjust(db, "NHL", 0.6) < 0.6
    assert cal.adjust(db, "NHL", None) is None
    text = cal.render_recalibration([rep])
    assert "было 70%, стало" in text and "КАЛИБРОВКА МОДЕЛИ" in text
    # повторный fit идемпотентен по параметрам
    rep2 = cal.fit(db, "NHL", now=NOW)
    assert abs(rep2["a"] - rep["a"]) < 1e-6


def test_fit_rejects_nonmonotonic_and_big_shift(tmp_path):
    db = cal.connect(str(tmp_path / "c.db"))
    # инверсия: высокие шансы проигрывают, низкие выигрывают → a ≤ 0
    day = NOW.date().isoformat()
    for i in range(60):
        p = 0.9 if i < 30 else 0.3
        bid = rb.add_bet(db, date=day, sport="NHL", match=f"M{i} vs O{i}",
                         market="ml", side="home", point="", stake_pct=0.005,
                         odds=1.6, fair_prob=p, actual_result="open", now=NOW)
        rb.settle_bet(db, bid, "lost" if i < 30 else "won", closing=1.7, now=NOW)
    rep = cal.fit(db, "NHL", now=NOW)
    assert not rep["fitted"] and "немонотонный" in rep["reason"]
    # большой разрыв модель/факт → сдвиг больше потолка 5 п.п.
    db2 = cal.connect(str(tmp_path / "c2.db"))
    _bets(db2, 60, 30, prob=0.8)
    rep = cal.fit(db2, "NHL", now=NOW)
    assert not rep["fitted"] and "потолка" in rep["reason"]


def test_apply_hockey_and_basketball_model_only(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "1")
    path = str(tmp_path / "c.db")
    monkeypatch.setattr(journal, "DEFAULT_DB", path)
    db = cal.connect(path)
    _bets(db, 60, 34, prob=0.6)
    assert cal.fit(db, "NHL", now=NOW)["fitted"]
    v = types.SimpleNamespace(model={"ml_home": 0.6, "ml_away": 0.4,
                                     "over_5.5": 0.55, "reg_home": 0.5,
                                     "reg_tie": 0.25, "reg_away": 0.25,
                                     "lam_home": 3.0})
    cal.apply_hockey(v)
    assert v.model["ml_home"] < 0.6
    assert abs(v.model["ml_home"] + v.model["ml_away"] - 1) < 1e-9
    assert abs(sum(v.model[k] for k in ("reg_home", "reg_tie", "reg_away")) - 1) < 1e-9
    assert v.model["lam_home"] == 3.0          # не-вероятности не трогаем
    # NBA: params нет → без изменений
    m = {"p_home": 0.6, "margin": 2.4, "sigma": 12.0, "total": 220}
    cal.apply_basketball(m)
    assert m["p_home"] == 0.6
    _bets(db, 60, 34, sport="NBA", market="ml", prob=0.6)
    assert cal.fit(db, "NBA", now=NOW)["fitted"]
    cal.apply_basketball(m)
    assert m["p_home"] < 0.6
    from statistics import NormalDist
    assert abs(m["margin"] - 12.0 * NormalDist().inv_cdf(m["p_home"])) < 1e-6


def test_maybe_recalibrate_threshold_and_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "1")
    db = cal.connect(str(tmp_path / "c.db"))
    _bets(db, 60, 34, prob=0.6)
    reps = cal.maybe_recalibrate(db, now=NOW)
    assert [r["sport"] for r in reps if r["fitted"]] == ["NHL"]
    assert cal.maybe_recalibrate(db, now=NOW) == []     # новых ставок нет
    _bets(db, 10, 6, prob=0.6)
    assert cal.maybe_recalibrate(db, now=NOW) == []     # 10 < 50
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "0")
    assert cal.maybe_recalibrate(db, now=NOW) == []
    assert cal.adjust(db, "NHL", 0.6) == 0.6


def test_cli_recalibrate(tmp_path, capsys):
    path = str(tmp_path / "c.db")
    db = cal.connect(path)
    _bets(db, 60, 34, prob=0.6)
    db.close()
    rc = cli.main(["recalibrate", "--sport", "nhl", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "КАЛИБРОВКА МОДЕЛИ" in out and "было 70%, стало" in out
