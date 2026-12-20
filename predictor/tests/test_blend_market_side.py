"""Blend уровня (sport, market, side) (19.12): миграция со sport PRIMARY KEY,
цепочка fallback specific → market-level → sport-level → дефолт 1.0,
сиды home_over/away_over/regsp, per-leg вес в blend_hockey, группировка CLV
в evening_settle. EV/prob/fair не трогаются — только вес мнения модели."""
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from footy import calibration as cal, settle_loop

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

_OLD_SCHEMA = """
CREATE TABLE calibration_params (
  sport TEXT PRIMARY KEY, a REAL NOT NULL, b REAL NOT NULL,
  n INTEGER NOT NULL, clv_mean REAL, max_shift_pp REAL, updated_at TEXT,
  blend REAL, blend_n INTEGER, blend_clv_mean REAL
);
"""


def test_migration_from_sport_pk(tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.executescript(_OLD_SCHEMA)
    db.execute("INSERT INTO calibration_params (sport, a, b, n, blend) "
               "VALUES ('NHL', 1.0, 0.0, 0, 0.6)")
    db.commit()
    db.close()
    db = cal.connect(path)
    assert cal.get_blend("NHL", db) == 0.6          # старая строка ниже сида = fallback
    assert cal.get_blend("NHL", db, "team", "home_over") == 1.0
    assert cal.get_blend("NHL", db, "team", "away_over") == 0.7
    assert cal.get_blend("NHL", db, "regsp", "home") == 0.8
    assert cal.get_blend("NHL", db, "regsp", "away") == 0.8
    assert cal.get_blend("NBA", db, "team", "home_over") == 1.0
    assert cal.get_blend("NHL", db, "unknown_market", "unknown_side") == 0.6
    assert cal.get_blend("unknown_sport", db) == 1.0
    db.close()


def test_unlearned_nhl_seed_lowered_to_07(tmp_path):
    """Невыученная строка NHL 1.0 снижается до 0.7; выученная (blend_n>0) — нет."""
    db = cal.connect(str(tmp_path / "low.db"))
    assert cal.get_blend("NHL", db) == 0.7
    db.execute("UPDATE calibration_params SET blend=1.0, blend_n=12 WHERE sport='NHL' "
               "AND market IS NULL AND side IS NULL")
    db.commit()
    cal.connect(str(tmp_path / "low.db"))
    assert cal.get_blend("NHL", db) == 1.0          # выученную не сбрасываем
    db.close()


def test_lookup_chain_fresh_seeds(tmp_path):
    db = cal.connect(str(tmp_path / "s.db"))
    assert cal.get_blend("NHL", db, "team", "home_over") == 1.0
    assert cal.get_blend("NHL", db, "unknown_market", "unknown_side") == 0.7
    assert cal.get_blend("unknown_sport", db, None, None) == 1.0
    assert cal.get_blend("NHL", db) == 0.7          # старые вызовы через fallback
    db.close()


def test_update_specific_market_and_sport_levels(tmp_path):
    db = cal.connect(str(tmp_path / "u.db"))
    rep = cal.update_calibration("NHL", [-0.1] * 15, db=db, now=NOW,
                                 market="team", side="away_over")
    assert rep["updated"] and abs(rep["new"] - 0.69) < 1e-9   # 0.7 + 0.1·(−0.1)
    assert cal.get_blend("NHL", db, "team", "away_over") == pytest.approx(0.69)
    assert cal.get_blend("NHL", db, "team", "home_over") == 1.0
    assert cal.get_blend("NHL", db) == 0.7          # sport-level не тронут
    rep = cal.update_calibration("NHL", [-0.1] * 15, db=db, now=NOW, market="regsp")
    assert rep["updated"] and abs(rep["new"] - 0.79) < 1e-9   # 0.8 + 0.1·(−0.1)
    assert cal.get_blend("NHL", db, "regsp", "home") == pytest.approx(0.79)
    assert cal.get_blend("NHL", db, "regsp", "away") == pytest.approx(0.79)
    db.close()


def test_unique_index_blocks_duplicates(tmp_path):
    db = cal.connect(str(tmp_path / "uq.db"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO calibration_params (sport, a, b, n, blend, market, side) "
                   "VALUES ('NHL', 1.0, 0.0, 0, 1.0, 'team', 'home_over')")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO calibration_params (sport, a, b, n, blend) "
                   "VALUES ('NHL', 1.0, 0.0, 0, 1.0)")   # второй sport-level NULL/NULL
    db.close()


def test_blend_hockey_per_leg_weights(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "1")
    db = cal.connect(str(tmp_path / "h.db"))
    monkeypatch.setattr(cal, "connect", lambda path=None: db)
    v = SimpleNamespace(model={}, bets=[
        SimpleNamespace(model=0.8, prob=0.6, key=("ml", "home")),
        SimpleNamespace(model=0.7, prob=0.5, key=("regsp", "away", "1.5")),
        SimpleNamespace(model=0.7, prob=0.5, key=("team", "away_over", "2.5")),
    ])
    cal.blend_hockey(v)
    assert abs(v.bets[0].model - (0.7 * 0.8 + 0.3 * 0.6)) < 1e-9   # sport-level 0.7
    assert abs(v.bets[1].model - (0.8 * 0.7 + 0.2 * 0.5)) < 1e-9
    assert abs(v.bets[2].model - (0.7 * 0.7 + 0.3 * 0.5)) < 1e-9
    assert v.bets[1].prob == 0.5 and v.bets[2].prob == 0.5     # Shin не тронут
    db.close()


def test_picks_clv_learns_without_stakes(tmp_path):
    """12 settled матчей с picks-ногами и предматчевым fair → blend_n группы
    растёт до 12 без единой ставки; coupons/pnl не появляются; утренняя
    строка прогресса показывает 12/10."""
    from footy import advice_journal as aj, hockey_journal as hj
    db = aj.connect(str(tmp_path / "pc.db"))
    db.executescript(hj.SCHEMA)
    day = (NOW - timedelta(days=1)).date().isoformat()
    for i in range(12):
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (day + "T18:00:00+00:00", i, f"H{i}", f"A{i}", day + "T20:00:00Z"))
        sid = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best) VALUES (?,?,?,?,?,?,?)",
                   (sid, i, "regsp", "away", "1.5", 0.6, 1.6))
        db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
                   "point, price, prob, model, ev, confidence, advice_top) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                   (sid, i, f"Фора A{i} +1.5", "regsp", "away", "1.5", 1.5,
                    0.6, 0.6, -0.1, "можно (маржа Пари)"))
        # закрывающий снимок позже совета и до старта (окно _closing)
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (day + "T19:00:00+00:00", i, f"H{i}", f"A{i}", day + "T20:00:00Z"))
        sid2 = db.execute("SELECT MAX(id) FROM nhl_snapshots").fetchone()[0]
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best) VALUES (?,?,?,?,?,?,?)",
                   (sid2, i, "regsp", "away", "1.5", 0.6, 1.6))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (i, 2, 2, "REG"))
    db.commit()
    out = settle_loop.evening_settle(db, now=NOW)
    rep = next(r for r in out["blend_updates"]
               if r["sport"] == "NHL" and r["market"] == "regsp" and r["side"] == "away")
    assert rep["updated"] and rep["n"] == 12
    assert rep["new"] == pytest.approx(0.79)      # сид 0.8 + 0.1·(−0.1)
    assert db.execute("SELECT COUNT(*) FROM coupons").fetchone()[0] == 0
    m = settle_loop.morning_report(db, now=NOW)
    assert m["blend_picks"]["NHL"]["n"] == 12
    assert "NHL blend_n (из picks-CLV): 12/10 (regsp/away)" in settle_loop.render_report(m)
    db.close()


def test_settle_groups_clv_by_market_side(tmp_path):
    from footy import advice_journal as aj, real_bets as rb
    db = aj.connect(str(tmp_path / "set.db"))
    db.executescript(rb.SCHEMA)
    day = (NOW - timedelta(days=1)).date().isoformat()
    for i in range(12):
        bid = rb.add_bet(db, date=day, sport="nhl", match=f"H{i} vs A{i}",
                         market="ml", side="home", point="", stake_pct=0.005,
                         odds=1.9, fair_prob=0.6)
        rb.settle_bet(db, bid, "won", closing=2.0)      # CLV −5%
        bid = rb.add_bet(db, date=day, sport="nhl", match=f"H{i} vs A{i}",
                         market="team", side="away_over", point="2.5",
                         stake_pct=0.005, odds=1.8, fair_prob=0.6)
        rb.settle_bet(db, bid, "won", closing=2.0)      # CLV −10%
    out = settle_loop.evening_settle(db, now=NOW)
    by = {(r["sport"], r["market"], r["side"]): r for r in out["blend_updates"]}
    away = by[("NHL", "team", "away_over")]
    assert away["updated"] and away["n"] == 12
    assert away["new"] == pytest.approx(0.69)           # сид 0.7 + 0.1·(−0.10)
    sport = by[("NHL", None, None)]
    assert sport["n"] == 24 and sport["updated"]
    db.close()
