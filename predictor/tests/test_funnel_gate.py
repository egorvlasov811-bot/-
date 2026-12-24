"""Спека 24.12: воронка отбора с порогом MIN_SAMPLE=30. n<30 → insufficient
(не гейтит); n>=30 и winrate<break_even → toxic (гейт, used=0); n>=30 и
winrate>=break_even и clv>0 → approved; winrate>=break_even но clv<=0 → watch
(не гейтит, NHL не ломается). Гейт только в decide/песочнице; premium цел."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from footy import funnel, hockey_journal as hj, settle_loop, vbank

NOW = datetime.now(timezone.utc)
DAY = NOW.date().isoformat()
KO = (NOW + timedelta(hours=2)).isoformat()


def _db(tmp_path):
    db = vbank.connect(str(tmp_path / "fg.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(funnel.SCHEMA)
    return db


def _funnel(db, sport, market, side, n, wr, be, clv, ev=0.05):
    db.execute("INSERT OR REPLACE INTO funnel_stats (sport, market, side, n_closed, "
               "winrate, break_even, clv, model_ev, updated_at) "
               "VALUES (?,?,?,?,?,?,?,?,?)",
               (sport, market, side, n, wr, be, clv, ev, NOW.isoformat()))
    db.commit()


def _cand(db, sport, market, side, padj=0.70, price=1.60):
    ref = json.dumps({"k": "us", "sp": sport, "conf": True,
                      "key": [market, side, ""]})
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (DAY, KO, "H", "A", f"{market} {side}", "total", sport,
                padj, padj, price, "pari", padj * price - 1, ref, KO, "ru"))
    db.commit()


def test_insufficient_not_gated_and_compute_smoke(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _funnel(db, "nba", "totals", "under", 10, 0.50, 0.60, 0.01)
    assert funnel.gate_block(db, "basketball", "totals", "under") is False
    _cand(db, "basketball", "totals", "under")
    assert vbank.decide(db, now=NOW) == 1
    # compute агрегирует закрытые ноги с CLV (monkeypatch graded-источника)
    legs = [{"market": "totals", "side": "over", "price": 1.9, "ev": 0.1,
             "outcome": 1, "clv": 0.02},
            {"market": "totals", "side": "over", "price": 1.9, "ev": 0.1,
             "outcome": -1, "clv": 0.01}]
    monkeypatch.setattr(settle_loop, "_graded_picks",
                        lambda db, day, sport: legs if sport == "nhl" else [])
    n = funnel.compute_funnel_stats(db, days=1, now=NOW)
    assert n == 1
    row = funnel.get(db, "nhl", "totals", "over")
    assert row["n_closed"] == 2 and funnel.status(row) == "insufficient"


def test_toxic_gates_used_zero(tmp_path):
    db = _db(tmp_path)
    _funnel(db, "nba", "totals", "under", 81, 0.605, 0.654, 0.01)
    assert funnel.gate_block(db, "basketball", "totals", "under") is True
    _cand(db, "basketball", "totals", "under")
    assert vbank.decide(db, now=NOW) == 0
    assert db.execute("SELECT used FROM vbank_cands").fetchone()[0] == 0


def test_approved_passes(tmp_path):
    db = _db(tmp_path)
    _funnel(db, "nhl", "totals", "over", 40, 0.60, 0.52, 0.02)
    assert funnel.status(funnel.get(db, "nhl", "totals", "over")) == "approved"
    assert funnel.gate_block(db, "hockey", "totals", "over") is False
    _cand(db, "hockey", "totals", "over")
    assert vbank.decide(db, now=NOW) == 1


def test_nhl_working_market_not_cut_even_negative_clv(tmp_path):
    db = _db(tmp_path)
    # winrate>=break_even но CLV<=0 → watch, НЕ гейт (NHL не ломается)
    _funnel(db, "nhl", "regsp", "away", 414, 0.55, 0.52, -0.01)
    assert funnel.status(funnel.get(db, "nhl", "regsp", "away")) == "watch"
    assert funnel.gate_block(db, "hockey", "regsp", "away") is False
    _cand(db, "hockey", "regsp", "away")
    assert vbank.decide(db, now=NOW) == 1


def test_nba_ml_toxic_on_live_like_sample(tmp_path, monkeypatch):
    db = _db(tmp_path)
    legs = [{"market": "ml", "side": "home", "price": 1.53, "ev": 0.05,
             "outcome": 1 if i < 49 else -1, "clv": 0.01} for i in range(81)]
    monkeypatch.setattr(settle_loop, "_graded_picks",
                        lambda db, day, sport: legs if sport == "nba" else [])
    funnel.compute_funnel_stats(db, days=1, now=NOW)
    row = funnel.get(db, "nba", "ml", "home")
    assert row["n_closed"] == 81
    assert row["winrate"] == pytest.approx(49 / 81)
    assert row["break_even"] == pytest.approx(1 / 1.53)
    assert funnel.status(row) == "toxic"
    assert funnel.gate_block(db, "basketball", "ml", "home") is True
