"""Kelly-стейк с поправкой на overconfidence: формула, ¼ fraction, пол 0.5%,
обрезка по дневному лимиту и экспозиции, fixed по умолчанию, CLI и карточки."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from footy import daily_alerts, dashboard, stake, value_bets as vb

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def test_kelly_formula_and_fraction():
    assert abs(stake.kelly_optimal(0.6, 2.0) - 0.2) < 1e-12   # (0.6·1−0.4)/1
    assert stake.kelly_optimal(0.4, 1.5) == 0.0                # нет перевеса
    assert stake.kelly_optimal(0.6, 1.0) == 0.0                # б=0
    rec = stake.recommend(0.65, 1.9, mode="kelly")
    assert abs(rec["optimal"] - (0.65 * 0.9 - 0.35) / 0.9) < 1e-12
    assert abs(rec["pct"] - 0.25 * rec["optimal"]) < 1e-12
    assert rec["text"] == f"{rec['pct'] * 100:.1f}% банка (Kelly {rec['optimal'] * 100:.1f}% × 0.25)"
    # пол 0.5%: крошечный положительный Kelly (p<0.8 — без де-байаса)
    tiny = stake.recommend(0.79, 1.27, mode="kelly")
    assert tiny["pct"] == 0.005
    # нет перевеса → 0, пол не применяется
    assert stake.recommend(0.5, 1.9, mode="kelly")["pct"] == 0.0


def test_kelly_uses_debiased_probability():
    """Сырая 0.85 → де-байас −3 п.п. → стейк считается от 0.82, не 0.85."""
    rec = stake.recommend(0.85, 1.5, mode="kelly")
    assert rec["p_used"] == 0.82
    assert abs(rec["optimal"] - stake.kelly_optimal(0.82, 1.5)) < 1e-12
    assert rec["optimal"] < stake.kelly_optimal(0.85, 1.5)
    raw = stake.recommend(0.85, 1.5, mode="kelly", debias=False)   # joint
    assert raw["p_used"] == 0.85 and raw["optimal"] > rec["optimal"]
    # fixed не де-байасит (поведение не меняется)
    fx = stake.recommend(0.85, 1.5)
    assert fx["p_used"] == 0.85 and fx["pct"] == vb.stake_pct(0.85 * 1.5 - 1)


def test_single_kelly_source():
    """vbank/value/theory делегируют формулу stake.py — без дублей."""
    from footy import theory, value, vbank
    assert abs(value.kelly_fraction(0.6, 2.0, 0.25, 0.05)
               - stake.kelly_fraction(0.6, 2.0, 0.25, 0.05)) < 1e-12
    assert abs(theory.kelly(0.6, 2.0) - stake.kelly_optimal(0.6, 2.0)) < 1e-12
    p, price, bank = 0.85, 1.5, 20000.0
    expect = min(stake.KELLY_F * stake.kelly_optimal(0.82, price) * bank,
                 vbank.SINGLE_MAX_SHARE * bank, vbank.MAX_SHARE * bank, 1e9)
    assert vbank.stake_for(p, price, 1e9, bank) == float(int(expect // 10 * 10))


def test_fixed_default_unchanged():
    rec = stake.recommend(0.65, 1.9)
    assert rec["mode"] == "fixed"
    assert rec["pct"] == vb.stake_pct(0.65 * 1.9 - 1)
    assert rec["text"] == f"{rec['pct'] * 100:.1f}% банка"   # без Kelly-суффикса


def test_caps_exposure_and_daily_limit(tmp_path):
    from footy import picks, real_bets as rb
    path = str(tmp_path / "s.db")
    picks.connect(path).close()         # таблица settings
    db = rb.connect(path)
    day = NOW.date().isoformat()
    for i in range(10):
        rb.add_bet(db, date=day, sport="NBA", match=f"H{i} vs A{i}", market="team",
                   side="home_over", point="110.5", stake_pct=0.01, odds=1.7,
                   fair_prob=0.6, actual_result="open", now=NOW)
    # экспозиция 7.42% > лимита 5% → остаток 0 → стейк 0
    rec = stake.recommend(0.65, 1.9, mode="kelly", db=db, now=NOW)
    assert rec["pct"] == 0.0 and rec["capped_by"] == "экспозиция"
    assert "обрезано" in rec["text"]
    # дневной лимит 500₽ при банке 10000 → 5% потолка
    db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('daily_limit', '500')")
    db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('bankroll', ?)",
               (json.dumps({"amount": 10000, "currency": "RUB"}),))
    db.execute("DELETE FROM real_bets")
    db.commit()
    rec = stake.recommend(0.65, 1.9, mode="kelly", db=db, now=NOW)
    assert abs(rec["pct"] - 0.05) < 1e-9 and rec["capped_by"] == "дневной лимит"
    assert rec["rub"] == 500.0


def test_mode_from_settings(tmp_path):
    from footy import picks
    db = picks.connect(str(tmp_path / "m.db"))
    assert stake.mode(db) == "fixed"
    db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('stake_mode', 'kelly')")
    db.commit()
    assert stake.mode(db) == "kelly"


def _value_db(path):
    from footy import picks
    db = picks.connect(path)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT,
      game_id INTEGER, home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL);
    CREATE TABLE IF NOT EXISTS nhl_lines (snapshot_id INTEGER, game_id INTEGER,
      market TEXT, side TEXT, point TEXT, fair REAL, best REAL, ru REAL);
    """)
    start = (NOW + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots VALUES (1, ?, 1, 'H', 'A', ?, .6, .65)",
               (NOW.isoformat(), start))
    db.execute("INSERT INTO nhl_lines VALUES (1, 1, 'ml', 'home', '', .65, 1.6, 1.6)")
    db.commit()
    db.close()


def test_cli_stake_mode(tmp_path, capsys):
    path = str(tmp_path / "v.db")
    _value_db(path)
    rc = daily_alerts.main(["--dry-run", "--no-journal", "--no-report", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "% банка" in out and "Kelly" not in out
    rc = daily_alerts.main(["--dry-run", "--no-journal", "--no-report",
                            "--stake-mode", "kelly", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "Kelly" in out and "× 0.25" in out


def test_dashboard_card_shows_stake(tmp_path):
    from footy import vbank
    db = vbank.connect(str(tmp_path / "p.db"))
    start = (NOW + timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
               "grp, sport, prob, padj, price, book, ev, ref, ts, src) VALUES "
               "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (start[:10], start, "NHL", "H", "A", "H победа", "outcome", "hockey",
                0.85, 0.85, 1.5, "pari", 0.275,
                json.dumps({"k": "us", "conf": True}), NOW.isoformat(), "ru"))
    db.commit()
    b = dashboard._premium_board(db)
    leg = b["windows"][0]["legs"][0]
    assert leg["stake_rec"]["mode"] == "fixed"
    assert leg["stake_rec"]["text"].endswith("% банка")
    db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('stake_mode', 'kelly')")
    db.commit()
    b2 = dashboard._premium_board(db)
    assert "Kelly" in b2["windows"][0]["legs"][0]["stake_rec"]["text"]
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "стейк ${l.stake_rec.text}" in html
