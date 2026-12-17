"""Калибровка на ВСЕХ исходах (не circular), валидация shadow-фич по Brier,
paper-банк как симуляция с дневным стопом/экспозицией и simulated=True.
Офлайн: только мок-БД (гард conftest)."""
from datetime import datetime, timedelta, timezone

from footy import feature_validate as fv, hockey_journal as hj
from footy import model_audit as ma, stake, value_bets as vb, vbank

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _db(tmp_path):
    from footy import hockey_factors as hf, picks as pk
    path = str(tmp_path / "cal.db")
    db = hj.connect(path)
    pk.connect(path).close()
    hf.connect(db)
    return db


def _games(db, n, win_frac, m_home=0.85):
    for i in range(n):
        won = i < int(n * win_frac)
        hg, ag = (3, 1) if won else (1, 3)
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, "
                   "start, m_home) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (i + 1, NOW.isoformat(), i + 1, f"H{i}", f"A{i}",
                    (NOW + timedelta(hours=5)).isoformat(), m_home))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag) VALUES (?, ?, ?)",
                   (i + 1, hg, ag))
        db.execute("INSERT INTO nhl_lines VALUES (?, ?, 'ml', 'home', '', ?, NULL, NULL)",
                   (i + 1, i + 1, m_home))
    db.commit()


def test_all_outcomes_not_circular(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _games(db, 40, 0.8)                      # все исходы: 80% факт при p .85 → Δ −5
    for _ in range(30):                      # picks смещены отбором: 0% факт
        db.execute("INSERT INTO picks (prob, result, source) VALUES (.85, 0, 'sandbox')")
    db.commit()
    rel_all = ma.reliability(db, scope="all_outcomes")
    rel_picks = ma.reliability(db, scope="picks")
    b_all = next(b for b in rel_all if b["bucket"] == "80–90%")
    b_pk = next(b for b in rel_picks if b["bucket"] == "80–90%")
    assert b_all["n"] == 40 and b_all["significant"]
    assert abs(b_all["delta_pp"] - (-5.0)) < 1e-6
    assert abs(b_pk["delta_pp"] - (-85.0)) < 1e-6   # circular-смещение отбора
    shifts = ma.bucket_shifts(db)
    assert abs(shifts["80–90%"] - (-0.05)) < 1e-9   # capped ±5 п.п.
    assert abs(vb.debias(0.85, shifts=shifts) - 0.80) < 1e-9
    assert abs(vb.debias(0.85, shifts={}) - 0.82) < 1e-9   # защитный fallback
    monkeypatch.setattr(ma, "shifts_cached", lambda db=None, ttl=300: shifts)
    rec = stake.recommend(0.85, 1.5, mode="kelly")
    assert abs(rec["p_used"] - 0.80) < 1e-9        # stake берёт сдвиг из всех исходов
    rel_mkt = ma.reliability(db, scope="market")
    assert next(b for b in rel_mkt if b["bucket"] == "80–90%")["n"] == 40


def test_feature_validate_verdict(tmp_path):
    from footy import team_form
    db = _db(tmp_path)
    db.executescript(team_form.SCHEMA)
    for i in range(40):
        y = (i // 2) % 2 == 0   # пары, чтобы 2-fold фолды не совпали с классом
        hg, ag = (3, 1) if y else (1, 3)
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, "
                   "start, m_home) VALUES (?, ?, ?, ?, ?, ?, .6)",
                   (i + 1, NOW.isoformat(), i + 1, f"H{i}", f"A{i}",
                    (NOW + timedelta(hours=5)).isoformat()))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag) VALUES (?, ?, ?)",
                   (i + 1, hg, ag))
        # PDO-фича идеально предсказывает исход; travel — шум
        db.execute("INSERT INTO nhl_team_form (team, taken_at, pdo, travel_km) "
                   "VALUES (?, ?, ?, NULL)", (f"H{i}", NOW.isoformat(),
                                              1.05 if y else 0.95))
        # шум: среднее одинаково у чётных и нечётных i → нет сигнала об исходе
        db.execute("INSERT INTO nhl_team_form (team, taken_at, pdo, travel_km) "
                   "VALUES (?, ?, 1.0, ?)",
                   (f"A{i}", NOW.isoformat(), 5 + (1 if i % 4 in (0, 3) else -1)))
    db.commit()
    res = {r["feature"]: r for r in fv.validate(db)}
    assert res["pdo_diff"]["n"] == 40
    assert res["pdo_diff"]["brier_with"] < res["pdo_diff"]["brier_without"]
    assert res["pdo_diff"]["verdict"] == "валидировано, готово к вводу в EV"
    assert res["travel_away"]["verdict"].startswith("shadow")
    assert "недостаточно данных" in fv.render(fv.validate(_db(tmp_path)))


def test_paper_sim_stop_exposure_simulated(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setattr(ma, "shifts_cached", lambda db=None, ttl=300: {})
    d1 = "2026-12-10T10:00:00+00:00"
    d2 = "2026-12-11T10:00:00+00:00"
    seq = [(d1, 0), (d1, 0), (d1, 1), (d1, 1), (d2, 1), (d2, 1)]
    for i, (t, res) in enumerate(seq):
        db.execute("INSERT INTO picks (source, sport, grp, bet, prob, price, result, "
                   "kickoff, settled_at) VALUES ('sandbox', 'nhl', 'team', "
                   "'ИТБ 2.5', .7, 1.5, ?, ?, ?)", (res, t, t))
    db.commit()
    rep = vbank.paper_sim(db)
    assert rep["simulated"] is True
    assert rep["bets"] == 4                  # дневной стоп после 2 лузов: 2 из 4 дня 1
    assert rep["start"] == 10000 and rep["target"] == 100000
    assert "гипотеза" in rep["disclaimer"] and "CLV" in rep["disclaimer"]
    assert 0 <= rep["progress"] <= 1
    # экспозиция: крупный Kelly обрезается лимитом 5% банка
    db.execute("DELETE FROM picks")
    db.execute("INSERT INTO picks (source, sport, grp, bet, prob, price, result, "
               "kickoff, settled_at) VALUES ('sandbox', 'nhl', 'team', 'ИТБ 2.5', "
               ".9, 1.5, 0, ?, ?)", (d1, d1))
    db.commit()
    rep2 = vbank.paper_sim(db)
    assert rep2["curve"][1]["bank"] == 9500.0   # ровно 5% банка, не Kelly 20%


def test_wiring_cli_dashboard(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "footy" / "static" / "dashboard.html").read_text(encoding="utf-8")
    assert 'id="paper"' in html and "Paper-банк (симуляция)" in html
    assert "не обещание" in html and "disclaimer" in html
    dash = (root / "footy" / "dashboard.py").read_text(encoding="utf-8")
    assert 'out["paper_bank"]' in dash
    cli = (root / "footy" / "cli.py").read_text(encoding="utf-8")
    assert 'sub.add_parser("feature-validate"' in cli
