"""Монте-Карло банка: симуляция когорт, дневной стоп, CLI и блок дашборда.
Только чтение БД — 0 запросов к API (офлайн-гард conftest)."""
import json
from datetime import datetime, timezone

from footy import cli, dashboard, mc_sim as mc, real_bets as rb

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def test_simulate_deterministic_edges():
    win = mc.simulate(1.0, 1.9, 0.01, 20000, 100, runs=50, seed=1)
    assert win["ruin"] == 0 and win["plus"] == 1.0
    assert abs(win["median"] - (20000 + 100 * 200 * 0.9)) < 1e-6
    lose = mc.simulate(0.0, 1.9, 0.01, 20000, 100, runs=50, seed=1)
    assert lose["ruin"] == 1.0 and lose["plus"] == 0.0
    assert lose["median"] < 20000
    mid = mc.simulate(0.55, 1.9, 0.01, 20000, 200, runs=500, seed=7)
    assert mid["p5"] <= mid["median"] <= mid["p95"]
    assert 0 <= mid["avg_dd"] <= mid["max_dd"] <= 1


def test_daily_stop_skips_rest_of_day():
    # winrate 0: без стопа 10 лузов, со стопом 2 луза/день × 2 дня = 4
    no_stop = mc.simulate(0.0, 1.9, 0.01, 20000, 10, runs=5, seed=1)
    stop = mc.simulate(0.0, 1.9, 0.01, 20000, 10, runs=5, seed=1,
                       daily_stop=True, bets_per_day=5)
    assert abs(no_stop["median"] - 18000) < 1e-6
    assert abs(stop["median"] - 19200) < 1e-6


def _settled(db, n=12, wins=7):
    day = NOW.date().isoformat()
    for i in range(n):
        bid = rb.add_bet(db, date=day, sport="NHL", match=f"H{i} vs A{i}",
                         market="totals", side="over", point="5.5", stake_pct=0.005,
                         odds=1.9, fair_prob=0.6, actual_result="open", now=NOW)
        rb.settle_bet(db, bid, "won" if i < wins else "lost", closing=1.85, now=NOW)


def test_cohorts_and_run_from_db(tmp_path):
    db = rb.connect(str(tmp_path / "m.db"))
    _settled(db)
    cs = mc.cohorts(db, source="real")
    assert cs and cs[0]["winrate"] == 7 / 12 and abs(cs[0]["odds"] - 1.9) < 1e-9
    rows = mc.run(db, bank=20000, days=10, runs=300, seed=42, now=NOW)
    assert rows and rows[0]["n_bets"] == 50
    assert 0 <= rows[0]["ruin"] <= 1 and rows[0]["p5"] <= rows[0]["median"]
    # фильтр когорты
    assert mc.run(db, cohort="tennis", runs=10, now=NOW) == []
    text = mc.render(rows, 20000)
    assert "МОНТЕ-КАРЛО БАНКА" in text and "P(разорение)" in text


def test_vbank_cohorts(tmp_path):
    from footy import vbank
    db = vbank.connect(str(tmp_path / "v.db"))
    for i in range(6):
        cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                         "VALUES (?, 'bank', 100, 1.9, 'single')", (NOW.isoformat(),))
        db.execute("INSERT INTO picks (created_at, source, coupon_id, sport, home, away, "
                   "kickoff, bet, grp, prob, price, stake, result) VALUES "
                   "(?, 'bank', ?, 'hockey', 'H', 'A', '2026-12-17T20:00:00Z', "
                   "'ТБ 5.5', 'goals', 0.6, 1.9, 100, ?)",
                   (NOW.isoformat(), cur.lastrowid, 1 if i < 4 else 0))
    db.commit()
    cs = mc.cohorts(db, source="vbank")
    assert cs and cs[0]["label"] == "vbank goals"
    assert abs(cs[0]["winrate"] - 4 / 6) < 1e-9


def test_cli_and_dashboard(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(mc, "_CACHE", {"ts": 0.0, "data": None})
    path = str(tmp_path / "c.db")
    db = rb.connect(path)
    _settled(db)
    db.close()
    rc = cli.main(["mc", "--days", "10", "--bank", "20000", "--runs", "200",
                   "--daily-stop", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "МОНТЕ-КАРЛО БАНКА" in out and "дневной стоп" in out
    rc = cli.main(["mc", "--days", "10", "--runs", "200", "--json", "--db", path])
    rows = json.loads(capsys.readouterr().out)
    assert rc == 0 and rows[0]["daily_stop"] is False and rows[0]["runs"] == 200
    d = dashboard.collect(path)
    assert "mc" in d and d["mc"]["rows"]
    # кэш: повторный вызов не пересчитывает
    assert dashboard.collect(path)["mc"] is d["mc"]
