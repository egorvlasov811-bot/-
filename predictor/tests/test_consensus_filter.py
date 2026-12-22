"""Спека 22.12 (консенсус-фильтр): consensus_price = среднее us-цен 3+ БК
{avg,min,max,books}; check_anomaly при отклонении Пари >2%; колонка
vbank_cands.anomaly; блок «⚠️ Аномалии Пари» в отчёте; пометка в premium."""
import json
from datetime import datetime, timezone

import pytest

from footy import settle_loop, us_odds, vbank

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
DAY = "2026-12-23"
KO = DAY + "T01:00:00Z"


def _us(db, prices):
    db.executescript(us_odds.SCHEMA)
    for i, p in enumerate(prices):
        db.execute("INSERT OR REPLACE INTO us_odds (sport, home, away, start, market, "
                   "side, point, book, price, taken_at) "
                   "VALUES ('nhl','H','A',?,'ml','home','',?,?,?)",
                   (KO, f"book{i}", p, NOW.isoformat()))
    db.commit()


def _cand(db, price):
    ref = json.dumps({"k": "us", "sp": "hockey", "conf": True,
                      "key": ["ml", "home", ""]})
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (DAY, KO, "H", "A", "Победа H", "outcome", "hockey",
                0.684, 0.684, price, "pari", 0.684 * price - 1, ref, KO, "ru"))
    db.commit()


def test_consensus_price_avg_min_max_books(tmp_path):
    db = vbank.connect(str(tmp_path / "c.db"))
    _us(db, [1.9, 2.0, 2.1])
    c = us_odds.consensus_price(db, "nhl", "H", "A", "ml", "home")
    assert c["avg"] == pytest.approx(2.0)
    assert c["min"] == pytest.approx(1.9) and c["max"] == pytest.approx(2.1)
    assert c["books"] == 3
    assert us_odds.consensus_price(db, "nhl", "X", "Y", "ml", "home") is None


def test_check_anomaly_threshold_and_min_books(tmp_path):
    db = vbank.connect(str(tmp_path / "a.db"))
    _us(db, [1.9, 2.0, 2.1])
    c = us_odds.consensus_price(db, "nhl", "H", "A", "ml", "home")
    assert us_odds.check_anomaly(1.80, c) is True     # −10% > 2%
    assert us_odds.check_anomaly(1.98, c) is False    # −1% < 2%
    assert us_odds.check_anomaly(1.80, None) is False
    db.execute("DELETE FROM us_odds")
    db.commit()
    _us(db, [1.9, 2.1])                               # только 2 БК
    c2 = us_odds.consensus_price(db, "nhl", "H", "A", "ml", "home")
    assert c2["books"] == 2
    assert us_odds.check_anomaly(1.80, c2) is False   # нужно 3+ БК


def test_cands_anomaly_column_set_and_clear(tmp_path):
    db = vbank.connect(str(tmp_path / "k.db"))
    _us(db, [1.9, 2.0, 2.1])
    _cand(db, 1.80)
    vbank._update_anomaly(db, DAY)
    assert db.execute("SELECT anomaly FROM vbank_cands").fetchone()[0] == 1
    db.execute("UPDATE vbank_cands SET price=1.98, ev=0.684*1.98-1")
    db.commit()
    vbank._update_anomaly(db, DAY)
    assert db.execute("SELECT anomaly FROM vbank_cands").fetchone()[0] == 0


def test_premium_block_marks_anomaly(tmp_path):
    db = vbank.connect(str(tmp_path / "p.db"))
    _us(db, [1.9, 2.0, 2.1])
    _cand(db, 1.80)
    db.execute("UPDATE vbank_cands SET padj=0.85, anomaly=1")
    db.commit()
    rows = settle_loop.premium_legs(db, DAY)
    assert rows and rows[0]["anomaly"] == 1
    assert "⚠️ anomaly" in settle_loop.render_premium_legs(rows)


def test_morning_anomalies_block(tmp_path):
    db = vbank.connect(str(tmp_path / "m.db"))
    _us(db, [1.9, 2.0, 2.1])
    _cand(db, 1.80)
    vbank._update_anomaly(db, DAY)
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert len(rep["anomalies"]) == 1
    text = settle_loop.render_report(rep)
    assert "⚠️ Аномалии Пари" in text
    assert "-10.0% vs консенсус 2.00 (3 БК)" in text
    db.execute("UPDATE vbank_cands SET anomaly=0")
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["anomalies"] == []
    assert "аномалий за день нет" in settle_loop.render_report(rep)
