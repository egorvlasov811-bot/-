"""Периодные ноги (22.12): доверие rolling-модели снижено миксом с рыночной
fair (PERIOD_BLEND=0.5) в vbank.record_us — padj/EV периодных кандидатов
меньше, не-периодные и ноги без оценки не трогаются; разовый пересчёт уже
записанных used=0 cands идемпотентен (маркер ref.pblend)."""
import json
from types import SimpleNamespace

import pytest

from footy import extra_markets, vbank

DAY = "2026-12-22"
START = DAY + "T20:00:00Z"


def _db(tmp_path):
    db = vbank.connect(str(tmp_path / "pb.db"))
    db.executescript(extra_markets.SCHEMA)
    return db


def _v():
    return SimpleNamespace(game=SimpleNamespace(home="H", away="A", start=START),
                           bets=[], ru_odds={})


def _extra(db, market="totals_p1", side="over", point="0.5", fair=0.47, ru=1.9):
    db.execute("INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, "
               "market, side, point, fair, ru, ev, home, away, start) "
               "VALUES ('hockey', 'gid1', ?, ?, ?, ?, ?, ?, ?, 'H', 'A', ?)",
               (START, market, side, point, fair, ru,
                round(fair * ru - 1, 4), START))
    db.commit()


def _est(adj):
    return lambda db, leg, home, away, window=5: {"adj": adj, "base": adj,
                                                "gates": [], "window": 5}


def _cand(db, monkeypatch):
    monkeypatch.setenv("FOOTY_BANK", "1")   # conftest глушит банк по умолчанию
    monkeypatch.setattr(vbank, "decide", lambda db, now=None: 0)


def test_period_leg_mixed_with_fair(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _extra(db)                                   # fair 0.47, rolling 0.94
    monkeypatch.setattr("footy.rolling_form.leg_estimate", _est(0.94))
    _cand(db, monkeypatch)
    vbank.record_us("hockey", _v(), db)
    r = db.execute("SELECT * FROM vbank_cands WHERE src='ru'").fetchone()
    assert r["prob"] == pytest.approx(0.47)      # fair не меняется
    assert r["padj"] == pytest.approx(0.5 * 0.94 + 0.5 * 0.47)
    assert r["ev"] == pytest.approx(0.705 * 1.9 - 1)
    assert json.loads(r["ref"])["pblend"] == 0.5


def test_period_leg_without_estimate_unchanged(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _extra(db)
    monkeypatch.setattr("footy.rolling_form.leg_estimate",
                        lambda db, leg, home, away, window=5: None)
    _cand(db, monkeypatch)
    vbank.record_us("hockey", _v(), db)
    r = db.execute("SELECT * FROM vbank_cands WHERE src='ru'").fetchone()
    assert r["padj"] == pytest.approx(0.47)
    assert r["ev"] == pytest.approx(0.47 * 1.9 - 1)
    assert "pblend" not in json.loads(r["ref"])


def test_non_period_extra_not_mixed(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _extra(db, market="team_totals", side="team1_over", point="2.5", fair=0.60)
    monkeypatch.setattr("footy.rolling_form.leg_estimate", _est(0.90))
    _cand(db, monkeypatch)
    vbank.record_us("hockey", _v(), db)
    r = db.execute("SELECT * FROM vbank_cands WHERE src='ru'").fetchone()
    assert r["padj"] == pytest.approx(0.90)      # полный матч — без микса
    assert "pblend" not in json.loads(r["ref"])


def test_repeat_record_does_not_double_blend(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _extra(db)
    monkeypatch.setattr("footy.rolling_form.leg_estimate", _est(0.94))
    _cand(db, monkeypatch)
    vbank.record_us("hockey", _v(), db)
    p1 = db.execute("SELECT padj FROM vbank_cands").fetchone()[0]
    vbank.record_us("hockey", _v(), db)
    p2 = db.execute("SELECT padj FROM vbank_cands").fetchone()[0]
    assert p1 == p2 == pytest.approx(0.705)


def _stored(db, used=0, market="totals_p1", adj=0.94, padj=0.94, bet=""):
    ref = {"k": "extra", "sp": "hockey", "market": market,
           "side": "over", "point": "0.5", "rolling": {"adj": adj}}
    bet = bet or ("ТБ 0.5 (1-й период)" if market != "team_totals" else "ИТБ H 2.5")
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts, src, used) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (DAY, START, "H", "A", bet, "goals", "hockey",
                0.47, padj, 1.9, "pari", padj * 1.9 - 1, json.dumps(ref),
                START, "ru", used))
    db.commit()


def test_migration_recomputes_stored_used0_once(tmp_path):
    db = _db(tmp_path)
    _stored(db)
    _stored(db, used=1, bet="ТБ 0.5 (1-й период) б")   # поставленная — не трогаем
    _stored(db, market="team_totals")            # не периодная — не трогаем
    vbank._migrate_period_blend(db)
    rows = db.execute("SELECT used, bet, padj, ev, ref FROM vbank_cands "
                      "ORDER BY used, bet").fetchall()
    mixed = [r for r in rows if json.loads(r["ref"]).get("pblend") is not None]
    assert len(mixed) == 1 and mixed[0]["used"] == 0
    assert mixed[0]["padj"] == pytest.approx(0.705)
    assert mixed[0]["ev"] == pytest.approx(0.705 * 1.9 - 1)
    untouched = [r for r in rows if r not in mixed]
    assert all(r["padj"] == pytest.approx(0.94) for r in untouched)
    vbank._migrate_period_blend(db)              # идемпотентно
    again = db.execute("SELECT padj FROM vbank_cands WHERE used=0 AND bet LIKE "
                       "'%период%'").fetchone()[0]
    assert again == pytest.approx(0.705)


def test_connect_runs_migration(tmp_path):
    db = _db(tmp_path)
    _stored(db)
    db.close()
    db2 = vbank.connect(str(tmp_path / "pb.db"))
    r = db2.execute("SELECT padj, ref FROM vbank_cands").fetchone()
    assert r["padj"] == pytest.approx(0.705)
    assert json.loads(r["ref"])["pblend"] == 0.5
