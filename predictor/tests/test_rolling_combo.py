"""Rolling-форма по периодам NHL, гейты ±8%, конструктор комбо с joint-
вероятностью и правилами, когорты ИТБ 0.5 p1 / Ф0 p1 в бэктесте."""
import json
from datetime import datetime, timedelta, timezone

from footy import (combo, hockey_journal as hj, line_backtest as lb,
                   rolling_form as rf)

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _games(db, n=4):
    """H vs A0..A{n-1}: hp1=[1,0,2,1], ap1=[0,0,1,1] (хронологически)."""
    hp, ap = [1, 0, 2, 1], [0, 0, 1, 1]
    for i in range(n):
        start = (NOW - timedelta(days=n - i)).isoformat().replace("+00:00", "Z")
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start, "
                   "g_home, g_away, g_confirmed) VALUES (?,?,?,?,?,?,?,?,?)",
                   (i + 1, NOW.isoformat(), i + 1, "H", f"A{i}", start,
                    "Goalie H", "Goalie A", 0))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, p1, "
                   "hp1, ap1, hp2, ap2) VALUES (?,?,?,?,?,?,?,?,?)",
                   (i + 1, 3, 1, "REG", hp[i] + ap[i], hp[i], ap[i], 1, 1))
    db.commit()


def test_form_metrics_and_trend(tmp_path):
    db = hj.connect(str(tmp_path / "r.db"))
    _games(db)
    f = rf.form(db, "H", window=8)
    p1 = f["periods"]["1"]
    assert p1["n"] == 4
    assert abs(p1["goals_for"] - 1.0) < 1e-9
    assert abs(p1["itb05"] - 0.75) < 1e-9
    assert abs(p1["f0"] - 0.75) < 1e-9        # 2 победы + 2 возврата
    assert p1["trend_goals"] == "растёт"      # наклон [1,0,2,1] = +0.2
    assert p1["vol_goals"] > 0
    assert rf.form(db, "A0")["periods"]["1"]["n"] == 1


def test_poisson_and_gates_cap(tmp_path):
    assert abs(rf.poisson_over(1.0, 0.5) - (1 - 2.718281828 ** -1)) < 1e-4
    db = hj.connect(str(tmp_path / "g.db"))
    _games(db)
    # предстоящий матч H–A0: вратари не подтверждены + A0 играл вчера (B2B)
    start = (NOW + timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start, "
               "g_home, g_away, g_confirmed) VALUES (99, ?, 99, 'H', 'A0', ?, 'GH', 'GA', 0)",
               (NOW.isoformat(), start))
    yesterday = (NOW - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (98, ?, 98, 'A0', 'X', ?)", (NOW.isoformat(), yesterday))
    db.commit()
    leg = {"market": "team_totals_p1", "side": "team1_over", "point": "0.5",
           "start": start, "ru": 1.8}
    est = rf.leg_estimate(db, leg, "H", "A0")
    assert est and est["mult"] == 1.08        # +8% бэкап +4% B2B → потолок +8%
    assert abs(est["adj"] - est["base"] * 1.08) < 1e-3
    assert any("бэкап" in g for g in est["gates"])
    assert est["ev"] is not None
    # фора: свой вратарь бэкап → −8%
    leg_sp = {"market": "spreads_p1", "side": "home", "point": "0",
              "start": start, "ru": 1.9}
    est_sp = rf.leg_estimate(db, leg_sp, "H", "A0")
    assert est_sp["mult"] >= 0.92


def test_joint_correlation_rules():
    leg = lambda p, t, team, ru=1.8: {"p": p, "type_key": t, "teams": (team,), "ru": ru}
    same = [leg(0.6, ("itb", "1", "over"), "H"), leg(0.7, ("itb", "1", "over"), "A")]
    j, corr = combo.joint_prob(same)
    assert corr == "высокая" and abs(j - 0.6 * 0.9) < 1e-9   # min·0.9, не произведение
    diff = [leg(0.6, ("itb", "1", "over"), "H"), leg(0.7, ("ptot", "1", "over"), "A")]
    j2, corr2 = combo.joint_prob(diff)
    assert corr2 == "низкая" and abs(j2 - 0.42) < 1e-9
    assert not combo._ok(same + [leg(0.65, ("itb", "1", "over"), "B")])  # 3 одного типа
    assert not combo._ok([leg(0.6, ("itb", "1", "over"), "H"),
                          leg(0.6, ("sp", "1", ""), "H"),
                          leg(0.6, ("ptot", "1", "over"), "H")])         # 3 на команду
    assert combo._ok(same)


def test_combo_build_from_db(tmp_path):
    db = hj.connect(str(tmp_path / "c.db"))
    _games(db)
    start = (NOW + timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    for i, (h, a) in enumerate((("H", "A0"), ("A1", "A2"), ("A2", "A3"))):
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)", (100 + i, NOW.isoformat(), 100 + i, h, a, start))
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best, ru) VALUES (?,?,?,?,?,?,?,?)",
                   (100 + i, 100 + i, "ptot", "1_over", "0.5", 0.65, 1.7, 1.7))
    db.commit()
    rep = combo.build(db, window=8, now=NOW)
    assert rep["pool"] >= 3
    assert rep["candidates"]
    c = rep["candidates"][0]
    assert 0.005 <= c["stake_pct"] <= 0.01 and c["ev"] >= 0
    assert c["corr"] in ("высокая", "низкая", "смешанная")
    assert len(c["legs"]) <= 3
    text = combo.render(rep)
    assert "КОМБО NHL" in text and "корреляция ног" in text
    # joint EV < 0 → отклонено, не предлагается
    db.execute("UPDATE nhl_lines SET ru=1.05 WHERE market='ptot'")
    db.commit()
    rep2 = combo.build(db, window=8, now=NOW)
    assert not rep2["candidates"] and rep2["rejected_negative_joint"] > 0


def test_outcome_spreads_period_and_backtest_cohorts(tmp_path):
    tp = (2, 0, 1, 1, 0, 2)
    assert hj.outcome("spreads_p1", "home", "0", 3, 1, "REG", team_periods=tp) == 1
    assert hj.outcome("spreads_p1", "away", "0", 3, 1, "REG", team_periods=tp) == -1
    assert hj.outcome("spreads_p1", "home", "-1.5", 3, 1, "REG", team_periods=tp) == 1
    tp0 = (1, 1, 0, 0, 0, 0)
    assert hj.outcome("spreads_p1", "home", "0", 2, 2, "REG", team_periods=tp0) == 0
    # когорты ИТБ 0.5 p1 / Ф0 p1 при n≥30
    db = hj.connect(str(tmp_path / "bt.db"))
    for i in range(32):
        start = (NOW + timedelta(hours=i + 1)).isoformat().replace("+00:00", "Z")
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)", (i + 1, NOW.isoformat(), i + 1,
                                            f"H{i}", f"A{i}", start))
        for market, side, point in (("team_totals_p1", "team1_over", "0.5"),
                                    ("spreads_p1", "home", "0")):
            db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, "
                       "point, fair, ru, ev, home, away, start) VALUES "
                       "('hockey',?,?,?,?,?,?,?,?,?,?,?)",
                       (f"ev{i}", NOW.isoformat(), market, side, point, 0.6, 1.7, 0.02,
                        f"H{i}", f"A{i}", start))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, hp1, ap1) "
                   "VALUES (?,?,?,?,?,?)", (i + 1, 3, 1, "REG", 2, 0))
    db.commit()
    rep = lb.run(db, days=30, sport="nhl", now=NOW)
    by = {c["label"]: c for c in rep["period_teams"]}
    assert by["ИТБ 0.5 p1"]["n"] == 32 and by["ИТБ 0.5 p1"]["fact"] == 1.0
    assert by["Ф0 p1"]["n"] == 32 and by["Ф0 p1"]["fact"] == 1.0
    assert "ИТБ 0.5 p1: модель 0.600" in lb.render(rep)


def test_combo_skips_degenerate_fair(tmp_path):
    """ptot с fair=0 (Pinnacle не дал период) и без rolling-оценки — не нога."""
    db = hj.connect(str(tmp_path / "d.db"))
    start = (NOW + timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 1, 'H', 'A', ?)", (NOW.isoformat(), start))
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
               "fair, best, ru) VALUES (1, 1, 'ptot', '1_over', '0.5', 0.0, NULL, 1.13)")
    db.commit()
    assert combo.period_legs(db, now=NOW) == []
    assert combo.build(db, now=NOW)["candidates"] == []


def test_combo_legs_debiased_before_joint(tmp_path):
    """Две ноги с сырой p=0.85 → joint считается от 0.82 (де-байас −3 п.п.),
    а не 0.85; повторного де-байаса joint нет (debias=False)."""
    db = hj.connect(str(tmp_path / "dj.db"))
    start = (NOW + timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    for i, (market, side) in enumerate((("team_totals_p1", "team1_over"),
                                        ("totals_p1", "over"))):
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)", (i + 1, NOW.isoformat(), i + 1,
                                            f"H{i}", f"A{i}", start))
        db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, "
                   "point, fair, ru, ev, home, away, start) VALUES "
                   "('hockey',?,?,?,?,?,?,?,?,?,?,?)",
                   (f"ev{i}", NOW.isoformat(), market, side, "0.5", 0.85, 1.3, 0.105,
                    f"H{i}", f"A{i}", start))
    db.commit()
    legs = combo.period_legs(db, now=NOW)
    assert len(legs) == 2
    assert all(abs(l["p"] - 0.82) < 1e-9 for l in legs)   # 0.85 − 0.03
    j, corr = combo.joint_prob(legs)
    assert corr == "низкая"                                # разные типы
    assert abs(j - 0.82 * 0.82) < 1e-9                     # не 0.85·0.85
    assert abs(j - 0.85 * 0.85) > 0.04
    rep = combo.build(db, now=NOW)
    assert rep["candidates"]
    assert abs(rep["candidates"][0]["joint"] - 0.82 * 0.82) < 1e-9
    from footy import stake
    rec = stake.recommend(j, 1.3 * 1.3, mode="kelly", debias=False)
    assert rec["p_used"] == j                              # без повторного де-байаса


def test_cli_combo(tmp_path, capsys):
    from footy import cli
    path = str(tmp_path / "cli.db")
    db = hj.connect(path)
    _games(db)
    start = (NOW + timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (100, ?, 100, 'H', 'A0', ?)", (NOW.isoformat(), start))
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
               "fair, best, ru) VALUES (100, 100, 'ptot', '1_over', '0.5', .65, 1.7, 1.7)")
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
               "fair, best, ru) VALUES (100, 100, 'ptot', '2_over', '0.5', .6, 1.8, 1.8)")
    db.commit()
    db.close()
    rc = cli.main(["combo", "--sport", "nhl", "--window", "8", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "КОМБО NHL" in out
    rc = cli.main(["combo", "--json", "--db", path])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and "candidates" in rep and rep["window"] == 8
