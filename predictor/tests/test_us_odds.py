"""us-цены The Odds API (спека 21.12, вариант пользователя): запрос только в
фикс-снимке 21:00 МСК (+3 кредита), цены в us_odds; best_price в vbank_cands
и строка отчёта «@X (БК) vs @Y (Пари)» — из сохранённых строк, только
отображение. Мок API: confirmed-заполнение, недоступность без падения,
регрессия цен Пари и гейтов."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from footy import advice_journal as aj, hockey_journal as hj
from footy import picks, real_bets as rb, settle_loop, us_odds, vbank

FIXED_NOW = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)   # 21:00 МСК
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"
HOME, AWAY = "Boston Bruins", "Toronto Maple Leafs"


def _db(tmp_path):
    db = sqlite3.connect(str(tmp_path / "us.db"))
    db.row_factory = sqlite3.Row
    return db


def _ev(home, away, books):
    bms = []
    for book, (ph, pa, ov, un) in books.items():
        bms.append({"key": book, "markets": [
            {"key": "h2h", "outcomes": [{"name": home, "price": ph},
                                        {"name": away, "price": pa}]},
            {"key": "totals", "outcomes": [
                {"name": "Over", "price": ov, "point": 5.5},
                {"name": "Under", "price": un, "point": 5.5}]}]})
    return {"home_team": home, "away_team": away,
            "commence_time": "2026-12-22T00:00:00Z", "bookmakers": bms}


class _FakeProvider:
    def __init__(self):
        self.calls = []

    def raw_events(self, sport, markets=""):
        self.calls.append(sport)
        if sport == "icehockey_nhl":
            return [_ev(HOME, AWAY, {"draftkings": (1.51, 2.60, 1.90, 1.90),
                                     "fanduel": (1.45, 2.70, 1.95, 1.85)})]
        return [_ev("Boston Celtics", "Miami Heat",
                    {"draftkings": (1.60, 2.40, 1.90, 1.90)})]


def test_collect_fixed_run_saves_and_best(tmp_path):
    db = _db(tmp_path)
    fake = _FakeProvider()
    assert us_odds.collect(db, now=FIXED_NOW, provider=fake) > 0
    assert sorted(fake.calls) == ["basketball_nba", "icehockey_nhl"]
    b = us_odds.best_for(db, "nhl", HOME, AWAY, "ml", "home")
    assert b == {"bookmaker": "draftkings", "price": 1.51}
    assert us_odds.best_for_leg(db, "hockey", HOME, AWAY, "ml", "home") == b
    assert us_odds.best_for_leg(db, "nhl", HOME, AWAY, "totals", "over", 5.5) == \
        {"bookmaker": "fanduel", "price": 1.95}
    # рег-тотал/ИТБ us-ценами не покрываются (основное время ≠ полный матч)
    assert us_odds.best_for_leg(db, "nhl", HOME, AWAY, "regtot", "over", 5.5) is None
    assert us_odds.collect(db, now=FIXED_NOW, provider=fake) == 0   # дедуп прогона
    assert len(fake.calls) == 2
    db.close()


def test_outside_fixed_window_no_requests(tmp_path):
    db = _db(tmp_path)
    fake = _FakeProvider()
    assert us_odds.collect(db, now=FIXED_NOW - timedelta(hours=3),
                           provider=fake) == 0
    assert fake.calls == []
    assert us_odds.best_for(db, "nhl", HOME, AWAY, "ml", "home") is None
    db.close()


def test_api_down_no_crash_and_none(tmp_path):
    db = _db(tmp_path)

    class Down:
        def raw_events(self, *a, **k):
            raise RuntimeError("401")

    assert us_odds.collect(db, now=FIXED_NOW, provider=Down()) == 0
    assert us_odds.best_for_leg(db, "nhl", HOME, AWAY, "ml", "home") is None
    db.close()


def test_record_us_best_price_display_only(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_BANK", "1")
    db = vbank.connect(str(tmp_path / "b.db"))
    us_odds.collect(db, now=FIXED_NOW, provider=_FakeProvider())
    g = SimpleNamespace(home=HOME, away=AWAY, start="2099-12-22T00:00:00Z")
    b = SimpleNamespace(label="ТБ 5.5", prob=0.62, best=2.15, avg=1.85, ru=1.95,
                        ru_book="pari", key=("totals", "over", "5.5"))
    gk = SimpleNamespace(name="A", confirmed=True)
    pin = {"pinnacle": {"totals": {"5.5": {"over": 1.8, "under": 2.0}}}}
    v = SimpleNamespace(game=g, bets=[b], per_book=pin, goalies=(gk, gk))
    assert vbank.record_us("hockey", v, db) == 1
    ru = db.execute("SELECT price, book, best_price FROM vbank_cands "
                    "WHERE src='ru'").fetchone()
    assert ru["price"] == 1.95 and ru["book"] == "pari"   # Пари не сломан
    assert json.loads(ru["best_price"]) == {"bookmaker": "fanduel", "price": 1.95}
    best = db.execute("SELECT price FROM vbank_cands WHERE src='best'").fetchone()
    assert best["price"] == 2.15                 # eu-best строка не тронута
    r = db.execute("SELECT price FROM picks WHERE source='bank'").fetchone()
    assert r["price"] == 2.15                    # стейк из eu-best, us-колонка мимо
    db.close()


def test_report_line_us_vs_pari(tmp_path):
    db = aj.connect(str(tmp_path / "r.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(rb.SCHEMA)
    db.executescript(us_odds.SCHEMA)
    db.execute("INSERT INTO us_odds (sport, home, away, start, market, side, "
               "point, book, price, taken_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
               ("nhl", HOME, AWAY, DAY + "T20:00:00Z", "ml", "home", "",
                "draftkings", 1.51, FIXED_NOW.isoformat()))
    bid = rb.add_bet(db, date=DAY, sport="nhl", match=f"{HOME} vs {AWAY}",
                     market="ml", side="home", point="", stake_pct=0.005,
                     odds=1.45, fair_prob=0.8)
    rb.settle_bet(db, bid, "won", now=NOW)
    sid = db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, "
                     "start) VALUES (?,?,?,?,?)",
                     (NOW.isoformat(), 1, HOME, AWAY,
                      DAY + "T20:00:00Z")).lastrowid
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, "
               "side, point, price, prob) VALUES (?,?,?,?,?,?,?,?)",
               (sid, 1, "П1", "ml", "home", "", 1.45, 0.8))
    db.execute("INSERT INTO betting_journal (ts, event_date, kind, source, home, "
               "away, bet, prob, price, stake, status, result, sport) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (NOW.isoformat(), DAY + "T20:00:00+00:00", "tip", "us", HOME, AWAY,
                "П1", 0.8, 1.45, 0.01, "ok", 1, "nhl"))
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert text.count("@1.51 (draftkings) vs @1.45 (Пари)") == 2   # совет + реальная
    db.close()
