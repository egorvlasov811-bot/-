"""Журнал реальных ставок (real_bets): EV/P&L, интерактивный CLI, когорты
и строгая изоляция от nhl_results / nba_results и виртуальных купонов."""
import io
import json
from datetime import datetime, timezone

import pytest

from footy import cli, real_bets as rb

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)


def _bet(db, i, *, sport="NHL", market="totals", side="over", point="6.5",
         odds=2.08, prob=0.50, won=True, stake=0.005, day="2026-12-15", result=None):
    return rb.add_bet(
        db, date=day, sport=sport, match=f"Team{i} vs Opp{i}", market=market,
        side=side, point=point, stake_pct=stake, odds=odds, fair_prob=prob,
        actual_result=result or ("won" if won else "lost"), now=NOW)


def test_schema_and_auto_ev_pnl(tmp_path):
    db = rb.connect(str(tmp_path / "rb.db"))
    cols = {r[1] for r in db.execute("PRAGMA table_info(real_bets)")}
    assert {"id", "date", "sport", "match", "market", "side", "point",
            "stake_pct", "odds", "fair_prob", "ev", "actual_result",
            "pnl", "settled_at"} <= cols

    wid = _bet(db, 1, odds=1.95, prob=0.54, won=True)
    row = db.execute("SELECT * FROM real_bets WHERE id=?", (wid,)).fetchone()
    assert row["sport"] == "NHL" and row["match"] == "Team1 vs Opp1"
    assert abs(row["ev"] - 0.053) < 1e-9              # 0.54 * 1.95 - 1
    assert abs(row["pnl"] - 0.00475) < 1e-9           # +0.475% банка
    assert row["actual_result"] == "won" and row["settled_at"]

    lid = _bet(db, 2, prob=0.44, won=False)
    lrow = db.execute("SELECT * FROM real_bets WHERE id=?", (lid,)).fetchone()
    assert lrow["pnl"] == -0.005 and lrow["ev"] < 0

    vid = _bet(db, 3, result="0.5")
    vrow = db.execute("SELECT * FROM real_bets WHERE id=?", (vid,)).fetchone()
    assert vrow["actual_result"] == "void" and vrow["pnl"] == 0.0

    oid = _bet(db, 4, result="open")
    orow = db.execute("SELECT * FROM real_bets WHERE id=?", (oid,)).fetchone()
    assert orow["actual_result"] == "open" and orow["pnl"] is None
    assert orow["settled_at"] is None

    with pytest.raises(ValueError, match="кэф"):
        _bet(db, 5, odds=0.95)
    with pytest.raises(ValueError, match="stake_pct"):
        _bet(db, 6, stake=0.10)
    with pytest.raises(ValueError, match="дата"):
        _bet(db, 7, day="15.12.2026")
    with pytest.raises(ValueError, match="исход"):
        _bet(db, 8, result="maybe")


def test_clv_columns_and_migration(tmp_path):
    """CLV-колонки есть в новой базе; старая база мигрирует без потери данных."""
    path = str(tmp_path / "rb.db")
    db = rb.connect(path)
    cols = {r[1] for r in db.execute("PRAGMA table_info(real_bets)")}
    assert {"closing_pinnacle_odds", "clv"} <= cols
    db.close()
    # имитируем старую схему: пересоздаём таблицу без CLV-колонок
    import sqlite3
    old = sqlite3.connect(path)
    old.execute("DROP TABLE real_bets")
    old.execute("CREATE TABLE real_bets (id INTEGER PRIMARY KEY, created_at TEXT, "
                "date TEXT, sport TEXT, \"match\" TEXT, market TEXT, side TEXT, "
                "point TEXT, stake_pct REAL, odds REAL, fair_prob REAL, ev REAL, "
                "actual_result TEXT DEFAULT 'open', pnl REAL, settled_at TEXT, note TEXT)")
    old.execute("INSERT INTO real_bets (created_at, date, sport, \"match\", market, "
                "stake_pct, odds) VALUES ('t', '2026-12-01', 'NHL', 'A–B', 'ml', 0.005, 1.9)")
    old.commit()
    old.close()
    db = rb.connect(path)                      # миграция добавляет колонки
    cols = {r[1] for r in db.execute("PRAGMA table_info(real_bets)")}
    assert {"closing_pinnacle_odds", "clv"} <= cols
    r = db.execute("SELECT odds, closing_pinnacle_odds, clv FROM real_bets").fetchone()
    assert r["odds"] == 1.9 and r["closing_pinnacle_odds"] is None and r["clv"] is None


def _rb_bet(db, odds=1.9, sport="nba", match="Boston Celtics vs New York Knicks",
         market="ml", side="home", point=""):
    return rb.add_bet(db, date="2026-12-10", sport=sport, match=match, market=market,
                      side=side, point=point, stake_pct=0.005, odds=odds)


def test_settle_clv_manual_closing(tmp_path):
    db = rb.connect(str(tmp_path / "rb.db"))
    bid = _rb_bet(db, odds=1.9)
    row = rb.settle_bet(db, bid, "won", closing=1.8)
    assert row["closing_pinnacle_odds"] == 1.8
    assert abs(row["clv"] - (1.9 / 1.8 - 1)) < 1e-9
    assert row["pnl"] is not None                     # P&L-логика не тронута


def test_settle_clv_auto_ml_from_results(tmp_path):
    """ml: закрытие — сырой кэф из nba_results (журнал дотянул после матча)."""
    db = rb.connect(str(tmp_path / "rb.db"))
    db.executescript("""
    CREATE TABLE nba_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL);
    CREATE TABLE nba_results (game_id INTEGER PRIMARY KEY, hs INTEGER, as_ INTEGER,
      ml_home REAL, ml_away REAL, spread REAL, total REAL);
    """)
    db.execute("INSERT INTO nba_snapshots VALUES (1,'2026-12-10T12:00:00+00:00',77,"
               "'Boston Celtics','New York Knicks','2026-12-11T00:00:00Z',.6,.62)")
    db.execute("INSERT INTO nba_results VALUES (77,110,102,1.75,2.10,-3.5,218.5)")
    db.commit()
    bid = _rb_bet(db, odds=1.9)
    row = rb.settle_bet(db, bid, "won")
    assert row["closing_pinnacle_odds"] == 1.75
    assert abs(row["clv"] - (1.9 / 1.75 - 1)) < 1e-9


def test_settle_clv_auto_totals_from_last_snapshot(tmp_path):
    """Не-ml: честный кэф последнего предматчевого снимка (1/fair)."""
    db = rb.connect(str(tmp_path / "rb.db"))
    db.executescript("""
    CREATE TABLE nba_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL);
    CREATE TABLE nba_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT,
      side TEXT, point TEXT, fair REAL, best REAL, ru REAL);
    """)
    for sid, taken, fair in ((1, "2026-12-10T12:00:00+00:00", 0.50),
                             (2, "2026-12-10T23:00:00+00:00", 0.55)):
        db.execute("INSERT INTO nba_snapshots VALUES (?, ?, 77, 'Boston Celtics',"
                   "'New York Knicks', '2026-12-11T00:00:00Z', .6, .62)", (sid, taken))
        db.execute("INSERT INTO nba_lines VALUES (?, 77, 'totals', 'over', '218.5', ?, 1.9, 1.85)",
                   (sid, fair))
    db.commit()
    bid = _rb_bet(db, odds=1.9, market="totals", side="over", point="218.5")
    row = rb.settle_bet(db, bid, "lost")
    assert row["closing_pinnacle_odds"] == round(1 / 0.55, 3)   # последний снимок до старта
    assert abs(row["clv"] - (1.9 / round(1 / 0.55, 3) - 1)) < 1e-9


def test_clv_report_cohorts_and_cli(tmp_path, capsys):
    db = rb.connect(str(tmp_path / "rb.db"))
    for odds, closing, res in ((1.4, 1.45, "won"), (1.9, 1.8, "lost"), (2.4, 2.5, "won")):
        bid = _rb_bet(db, odds=odds)
        rb.settle_bet(db, bid, res, closing=closing)
    rep = rb.clv_report(db, days=0)
    assert rep["settled"] == 3 and rep["with_clv"] == 3
    assert rep["total"]["n"] == 3
    assert 0 < rep["total"]["positive"] < 1           # плюс только 1.9/1.8; 1.4/1.45 и 2.4/2.5 — минус
    labels = {c["label"] for c in rep["cohorts"]}
    assert "NBA ml <1.5" in labels and "NBA ml 1.5–2.0" in labels and "NBA ml 2.0–3.0" in labels
    text = rb.render_clv(rep)
    assert "Средний CLV" in text and "Когорты" in text
    db.close()
    rc = cli.main(["clv-report", "--days", "0", "--db", str(tmp_path / "rb.db")])
    out = capsys.readouterr().out
    assert rc == 0 and "CLV РЕАЛЬНЫХ СТАВОК" in out


def test_list_action_and_filter(tmp_path, capsys):
    path = str(tmp_path / "rb.db")
    db = rb.connect(path)
    _rb_bet(db, odds=1.9)
    bid2 = _rb_bet(db, odds=2.1)
    rb.settle_bet(db, bid2, "won", closing=2.0)
    db.close()
    rc = cli.main(["real-bet", "list", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "РЕАЛЬНЫЕ СТАВКИ: 2" in out
    assert "⏳ №1" in out and "✅ №2" in out and "CLV" in out
    rc = cli.main(["real-bet", "list", "--status", "open", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "№1" in out and "№2" not in out
    rc = cli.main(["real-bet", "list", "--db", str(tmp_path / "empty.db")])
    assert rc == 0 and "пуст" in capsys.readouterr().out


def test_settle_open_bet(tmp_path):
    db = rb.connect(str(tmp_path / "rb.db"))
    bid = _bet(db, 1, odds=2.10, prob=0.50, result="open")
    row = rb.settle_bet(db, bid, "won", now=NOW)
    assert row["actual_result"] == "won"
    assert abs(row["pnl"] - 0.0055) < 1e-9
    assert row["settled_at"] == NOW.isoformat(timespec="seconds")
    assert rb.settle_bet(db, 999, "won") is None


def test_cli_interactive_add(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "rb.db")
    rb.connect(path).close()
    answers = iter([
        "2026-12-16", "nhl", "Nashville vs Chicago", "totals", "over", "6.5",
        "0.5%", "1.95", "54", "won",
    ])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    rc = cli.main(["real-bet", "add", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "EV: +5.30%" in out and "Записана реальная ставка №1" in out
    assert "+0.47% банка" in out
    db = rb.connect(path)
    row = db.execute("SELECT * FROM real_bets").fetchone()
    assert row["sport"] == "NHL" and row["point"] == "6.5"
    assert abs(row["stake_pct"] - 0.005) < 1e-9


def test_cli_flags_and_stats_format(tmp_path, capsys):
    path = str(tmp_path / "rb.db")
    rc = cli.main([
        "real-bet", "add", "--db", path, "--date", "2026-12-15", "--sport", "nba",
        "--match", "Detroit vs Boston", "--market", "ml", "--side", "away",
        "--stake-pct", "0.5", "--odds", "2.32", "--fair-prob", "48%",
        "--result", "won", "--no-input",
    ])
    assert rc == 0 and "Записана реальная ставка №1" in capsys.readouterr().out

    # 15 NHL Over 6.5 (7 побед по 2.08, 8 поражений) -> WR 46.7%, ROI -2.9%
    db = rb.connect(path)
    for i in range(15):
        _bet(db, i + 10, odds=2.08, won=i < 7)
    # ещё 21 андердог NBA по 2.32 (9 побед, 12 поражений) -> вместе 10/22
    for i in range(21):
        _bet(db, i + 40, sport="NBA", market="ml", side="home", point="",
             odds=2.32, prob=0.48, won=i < 9)
    db.close()

    rc = cli.main(["real-bet", "stats", "--db", path, "--days", "30"])
    out = capsys.readouterr().out
    assert rc == 0 and "ТОЛЬКО real_bets" in out
    assert "NHL Totals Over 6.5: 15 ставок, Win Rate 46.7%, ROI -2.9%" in out
    assert "NBA ML андердоги (кэф ≥2.0): 22 ставок, Win Rate 45.5%, ROI +5.5%" in out
    assert "P&L +0.60% банка" in out and "P&L +0.38% банка" in out

    rc = cli.main(["real-bet", "stats", "--db", path, "--sport", "nhl", "--json"])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and len(rep["cohorts"]) == 1 and rep["total"]["n"] == 15


def test_stats_ignore_nhl_nba_results_and_virtual_coupons(tmp_path, capsys):
    """nhl_results / nba_results и виртуальные купоны не влияют на аудит модели."""
    db = rb.connect(str(tmp_path / "rb.db"))
    db.executescript("""
    CREATE TABLE nhl_results (game_id INTEGER PRIMARY KEY, hg INTEGER, ag INTEGER);
    CREATE TABLE nba_results (game_id INTEGER PRIMARY KEY, hs INTEGER, as_ INTEGER);
    """)
    for i in range(50):
        db.execute("INSERT INTO nhl_results VALUES (?, 5, 2)", (i,))
        db.execute("INSERT INTO nba_results VALUES (?, 120, 110)", (i,))
    db.execute("INSERT INTO coupons (created_at, source, stake, price, result, payout) "
               "VALUES ('2026-12-15T10:00:00Z', 'value', 100, 3.0, 1.0, 300.0)")
    db.commit()

    assert rb.stats(db, days=0)["bets_total"] == 0
    _bet(db, 1, odds=1.80, prob=0.60, won=True)
    rep = rb.stats(db, days=0)
    assert rep["bets_total"] == 1 and rep["total"]["n"] == 1
    assert rep["cohorts"][0]["label"] == "NHL Totals Over 6.5"
    assert rep["cohorts"][0]["roi"] == pytest.approx(0.80)


def test_merge_points_and_open_only(tmp_path):
    db = rb.connect(str(tmp_path / "rb.db"))
    _bet(db, 1, point="5.5", odds=1.90, won=True)
    _bet(db, 2, point="6.5", odds=2.10, won=False)
    rep = rb.stats(db, days=0, merge_points=True)
    assert len(rep["cohorts"]) == 1 and rep["cohorts"][0]["n"] == 2
    text = rb.render_stats(rb.stats(db, days=0))
    assert "5.5" in text and "6.5" in text
