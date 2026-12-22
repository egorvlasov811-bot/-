"""Shadow-блок утреннего отчёта (спека 22.12): разбивка по спорту NHL/NBA
(💎/✅/⚠️ + winrate/CLV), футбол вне ЛЧ скрыт везде (агрегат/категории/blend),
ЛЧ-матчи (competition='UCL' в vbank_cands) показываются как «ЛЧ»;
регрессия NHL-агрегата и категорий."""
from datetime import datetime, timezone

from footy import real_bets as rb, settle_loop, vbank

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
DAY = "2026-12-21"


def _bet(db, sport, match, fair, odds, res=None):
    bid = rb.add_bet(db, date=DAY, sport=sport, match=match, market="totals",
                     side="over", point="5.5", stake_pct=0, odds=odds,
                     fair_prob=fair, origin="shadow")
    if res:
        rb.settle_bet(db, bid, res, now=NOW, closing=1.5)
    return bid


def test_sport_breakdown_nhl_nba(tmp_path):
    db = rb.connect(str(tmp_path / "ss.db"))
    _bet(db, "nhl", "H1 vs A1", 0.70, 1.60, "won")    # EV +12% 💎
    _bet(db, "nhl", "H2 vs A2", 0.66, 1.55, "lost")   # EV +2.3% ⚠️
    _bet(db, "nba", "B1 vs C1", 0.65, 1.60, "won")    # EV +4% ✅
    _bet(db, "nba", "B2 vs C2", 0.50, 1.55, "lost")   # EV −22.5% ⚠️
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    ss = rep["shadow_sports"]
    assert [c["sport"] for c in ss] == ["NHL", "NBA"]
    nhl, nba = ss
    assert (nhl["n"], nhl["won"], nhl["lost"], nhl["open"]) == (2, 1, 1, 0)
    assert (nhl["value"], nhl["ok"], nhl["weak"]) == (1, 0, 1)
    assert nhl["winrate"] == 0.5 and nhl["avg_clv"] is not None
    assert (nba["value"], nba["ok"], nba["weak"]) == (0, 1, 1)
    assert nba["winrate"] == 0.5
    text = settle_loop.render_report(rep)
    assert "👁️ Shadow по категориям и спорту:" in text
    assert "NHL: 💎1 ✅0 ⚠️1 → winrate 50%, CLV +" in text
    assert "NBA: 💎0 ✅1 ⚠️1 → winrate 50%, CLV +" in text
    # регрессия: NHL-агрегат и категории не сломались
    assert "👁️ Shadow (аналитика): 4 ставок, 2 зашло (50%)" in text
    assert "👁️ Shadow-советы по категориям:" in text
    db.close()


def test_football_non_ucl_hidden_everywhere(tmp_path):
    db = rb.connect(str(tmp_path / "fb.db"))
    db.executescript(vbank.SCHEMA)
    _bet(db, "nhl", "H1 vs A1", 0.70, 1.60, "won")
    _bet(db, "football", "Arsenal vs Chelsea", 0.60, 1.80, "won")  # не ЛЧ
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert [c["sport"] for c in rep["shadow_sports"]] == ["NHL"]
    assert rep["shadow"]["n"] == 1                 # агрегат без футбола
    assert sum(c["n"] for c in rep["shadow_cats"]) == 1
    text = settle_loop.render_report(rep)
    assert "Arsenal" not in text and "ЛЧ:" not in text
    assert "FOOTBALL blend" not in text            # calibration-блок без футбола
    assert all(b["sport"] != "FOOTBALL" for b in rep["blend"])
    db.close()


def test_football_ucl_shown(tmp_path):
    db = rb.connect(str(tmp_path / "ucl.db"))
    db.executescript(vbank.SCHEMA)
    db.execute("INSERT INTO vbank_cands (day, home, away, bet, competition, src) "
               "VALUES (?,?,?,?,?,?)",
               (DAY, "Real Madrid", "Barcelona", "ТБ 2.5", "UCL", "ru"))
    db.commit()
    _bet(db, "football", "Real Madrid vs Barcelona", 0.60, 1.80, "won")
    _bet(db, "football", "Arsenal vs Chelsea", 0.60, 1.80, "won")  # не ЛЧ — скрыт
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    sports = [c["sport"] for c in rep["shadow_sports"]]
    assert sports == ["ЛЧ"]
    assert rep["shadow_sports"][0]["n"] == 1
    assert rep["shadow"]["n"] == 1
    text = settle_loop.render_report(rep)
    assert "ЛЧ: 💎1 ✅0 ⚠️0 → winrate 100%" in text   # EV 0.6·1.8−1 = +8% 💎
    assert "Arsenal" not in text
    db.close()


def test_empty_day_no_sport_block(tmp_path):
    db = rb.connect(str(tmp_path / "e.db"))
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["shadow_sports"] == []
    assert "Shadow по категориям и спорту" not in settle_loop.render_report(rep)
    db.close()
