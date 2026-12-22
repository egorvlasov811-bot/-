"""Спека 22.12 (выбор «EV по Пари + anomaly»): best_price/us_odds НЕ меняют
EV/гейты/стейки; консенсус = медиана us-цен; anomaly при отклонении Пари >2%;
в отчёте источник кэфа (Пари) и плашка anomaly."""
import json
from datetime import datetime, timezone

import pytest

from footy import real_bets as rb, settle_loop, us_odds, vbank

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
DAY = "2026-12-21"


def _us(db, prices, market="ml", side="home", point=""):
    db.executescript(us_odds.SCHEMA)
    for i, p in enumerate(prices):
        db.execute("INSERT OR REPLACE INTO us_odds (sport, home, away, start, market, "
                   "side, point, book, price, taken_at) "
                   "VALUES ('nhl','H','A',?,?,?,?,?,?,?)",
                   (DAY + "T20:00:00Z", market, side, point, f"book{i}", p,
                    NOW.isoformat()))
    db.commit()


def test_consensus_is_mean_of_us_books(tmp_path):
    db = rb.connect(str(tmp_path / "u.db"))
    _us(db, [1.9, 2.0, 2.1])
    c = us_odds.consensus_for_leg(db, "nhl", "H", "A", "ml", "home")
    assert c["avg"] == pytest.approx(2.0) and c["books"] == 3
    assert c["min"] == pytest.approx(1.9) and c["max"] == pytest.approx(2.1)
    b = us_odds.best_for_leg(db, "nhl", "H", "A", "ml", "home")
    assert b["price"] == pytest.approx(2.1)     # best = максимум, не среднее


def test_anomaly_flag_threshold(tmp_path):
    db = rb.connect(str(tmp_path / "a.db"))
    _us(db, [1.9, 2.0, 2.1])                    # консенсус 2.0
    a = us_odds.anomaly_for_leg(db, "nhl", "H", "A", "ml", "home", None, 1.80)
    assert a["anomaly"] is True and a["dev"] == pytest.approx(-0.10)
    a = us_odds.anomaly_for_leg(db, "nhl", "H", "A", "ml", "home", None, 1.98)
    assert a["anomaly"] is False                # −1% < 2%
    assert us_odds.anomaly_for_leg(db, "nhl", "H", "A", "regtot", "over", "5.5",
                                   1.8) is None   # рег-тотал не покрыт us


def test_best_price_does_not_change_ev_or_gate(tmp_path):
    db = vbank.connect(str(tmp_path / "e.db"))
    ref = json.dumps({"k": "us", "sp": "hockey", "conf": True,
                      "key": ["ml", "home", ""]})
    ko = "2026-12-23T01:00:00Z"
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, padj, price, book, ev, ref, ts, src, best_price) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "H", "A", "Победа H", "outcome", "hockey",
                0.684, 0.684, 1.55, "pari", 0.684 * 1.55 - 1, ref, ko, "ru",
                json.dumps({"bookmaker": "draftkings", "price": 2.0})))
    db.commit()
    c = dict(db.execute("SELECT * FROM vbank_cands").fetchone())
    ev_before = c["ev"]
    assert vbank._sand_ok(c) is True
    assert c["ev"] == pytest.approx(ev_before)   # EV по Пари, не по best 2.0
    assert c["ev"] == pytest.approx(0.684 * 1.55 - 1)


def test_report_shows_source_and_anomaly(tmp_path):
    from footy import picks
    path = str(tmp_path / "r.db")
    picks.connect(path).close()
    db = rb.connect(path)
    _us(db, [1.9, 2.0, 2.1])
    bid = rb.add_bet(db, date=DAY, sport="nhl", match="H vs A", market="ml",
                     side="home", stake_pct=0.01, odds=1.80, fair_prob=0.6)
    rb.settle_bet(db, bid, "won", now=NOW, closing=1.7)   # блок только закрытых
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert "@1.80 (Пари)" in text
    assert "⚠️ anomaly: Пари -10.0% vs консенсус 2.00 (3 БК)" in text
    db.close()
