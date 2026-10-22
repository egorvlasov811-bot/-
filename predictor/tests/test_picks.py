from datetime import date, datetime, timezone

import pytest

from footy import picks, props
from footy.data.moneypuck import MoneyPuck
from footy.data.rusnap import SnapStore, _implied


class FakeRes:
    def __init__(self, fb=None, stats=None, us=None):
        self.fb, self.stats, self.us = fb or {}, stats or {}, us or {}
        self.stat_calls = 0

    def football_any(self, day):
        return self.fb.get(day, [])

    def football_stats(self, fid):
        self.stat_calls += 1
        return self.stats.get(fid)

    def us_day(self, sport, day):
        return self.us.get(day, [])


def fx(fid, home, away, hg, ag, utc="2026-10-21T19:00:00+00:00"):
    return {"id": fid, "home": home, "away": away, "hg": hg, "ag": ag, "utc": utc,
            "status": "FT", "league": "UEFA Champions League"}


@pytest.fixture
def db(tmp_path):
    return picks.connect(str(tmp_path / "t.db"))


NOW = datetime(2026, 10, 22, 9, 0, tzinfo=timezone.utc)


def test_group_of():
    assert picks.group_of("Ж/К ТБ (3.5)") == "cards"
    assert picks.group_of("Угловые ТМ (9.5)") == "corners"
    assert picks.group_of("ИТБ1 (1.5)") == "team"
    assert picks.group_of("ТМ (2.5)") == "goals"
    assert picks.group_of("Обе забьют: да") == "btts"
    assert picks.group_of("X2") == "outcome"
    assert picks.group_of("Арсенал не проиграет и ТМ 3.5") == "combo"


def test_footy_pick_graded_with_cards_and_dedup(db):
    for _ in range(2):   # тот же совет дважды за день — одна запись
        picks.add_pick(db, source="footy", home="Club Brugge KV", away="Racing Club de Lens",
                       kickoff="2026-10-21T19:00:00Z", bet="Ж/К ТБ (3.5)", prob=0.6,
                       price=1.70, status="VALUE")
    picks.add_pick(db, source="footy", home="Club Brugge KV", away="Racing Club de Lens",
                   kickoff="2026-10-21T19:00:00Z", bet="Обе забьют: да", prob=0.71,
                   price=1.32, status="LEAN")
    res = FakeRes(fb={"2026-10-21": [fx(1, "Club Brugge KV", "Lens", 3, 0)]},
                  stats={1: {"yc": 4, "rc": 0, "corners": 6}})
    assert picks.grade(db, res, NOW) == 2
    rows = {r["bet"]: r["result"] for r in db.execute("SELECT * FROM picks")}
    assert rows == {"Ж/К ТБ (3.5)": 1.0, "Обе забьют: да": 0.0}
    assert res.stat_calls == 1          # статистика — только для карточек
    rep = picks.report(db)
    assert rep["footy"]["all"]["n"] == 2
    assert rep["footy"]["by_group"]["cards"]["roi"] == pytest.approx(0.70)
    assert "Архив" in picks.render(rep)


def test_not_graded_before_match_end(db):
    picks.add_pick(db, source="footy", home="A", away="B", kickoff="2026-10-22T08:00:00Z",
                   bet="П1", prob=0.5, price=2.1)
    assert picks.grade(db, FakeRes(), NOW) == 0


def test_user_express_russian_names_and_push(db):
    text = ("21.10\nБавария - Арсенал: Арсенал не проиграет и ТМ 3.5 2.60\n"
            "Брюгге - Ланс: ТБ 3 1.50\nсумма 400")
    cid, c = picks.record_user(db, text, today=date(2026, 10, 22))
    assert cid and len(c.legs) == 2 and c.stake == 400 and c.price == pytest.approx(3.9)
    res = FakeRes(fb={"2026-10-21": [fx(1, "Bayern München", "Arsenal", 2, 2),
                                     fx(2, "Club Brugge KV", "Lens", 3, 0)]})
    picks.grade(db, res, NOW)
    legs = [r["result"] for r in db.execute("SELECT result FROM picks ORDER BY id")]
    assert legs == [0.0, 0.5]        # 2:2 — ТМ 3.5 мимо; ТБ 3 при 3 голах — возврат
    cp = db.execute("SELECT * FROM coupons").fetchone()
    assert cp["result"] == 0.0 and cp["payout"] == 0
    rep = picks.report(db)
    assert rep["coupons"]["profit"] == -400


def test_user_cashout_and_win(db):
    picks.record_user(db, "Наполи - Будё: П1 1.64\nсумма 100\nвыиграл", today=date(2026, 10, 20))
    picks.record_user(db, "Сити - АЕК: П1 1.10\nПорту - ПСВ: X2 1.6\nсумма 400\nпродал 310",
                      today=date(2026, 10, 20))
    rep = picks.report(db)
    assert rep["coupons"]["settled"] == 2
    assert rep["coupons"]["returned"] == pytest.approx(164 + 310)
    assert rep["coupons"]["cashouts"] == 1


def test_settle_us_hockey():
    assert picks.settle_us("Победа Ottawa Senators (с ОТ)", "Ottawa Senators",
                           "Florida Panthers", 5, 1) == 1.0
    assert picks.settle_us("Фора Philadelphia Flyers +1.5", "Buffalo Sabres",
                           "Philadelphia Flyers", 1, 3) == 1.0
    assert picks.settle_us("ТБ 6.5", "A", "B", 3, 3) == 0.0


def test_hockey_pick_graded_via_us_results(db):
    picks.add_pick(db, source="footy", sport="hockey", home="Ottawa Senators",
                   away="Florida Panthers", kickoff="2026-10-21T23:30:00Z",
                   bet="Фора Ottawa Senators +1.5", prob=0.71, price=1.40)
    res = FakeRes(us={"2026-10-21": [{"home": "Ottawa Senators", "away": "Florida Panthers",
                                      "hg": 5, "ag": 1, "final": True}]})
    assert picks.grade(db, res, NOW) == 1


def test_yellows_only_shifts_down():
    fair = {"2.5": 0.70, "3": 0.63, "3.5": 0.52, "4": 0.40, "4.5": 0.33}
    y = props.yellows_only(fair, 0.5)
    assert y["3.5"] == pytest.approx(0.5 * 0.52 + 0.5 * 0.33)
    assert y["2.5"] < 0.70
    assert props.yellows_only(fair, 0) == fair
    assert 3.4 < props.implied_mean(fair) < 4.2


def test_cards_calibration(db):
    db.execute("INSERT INTO match_stats (sport, home, away, day, yc, rc, cards_mean) "
               "VALUES ('football','A','B','2026-10-21',3,1,4.0)")
    c = picks.cards_calibration(db)
    assert c["n"] == 1 and c["gap"] == pytest.approx(1.0) and c["yellow_red"] == 4


def test_snapstore_keeps_first_and_dedups(tmp_path):
    s = SnapStore(str(tmp_path / "s.db"))
    o1 = {"1x2": {"home": 2.0, "draw": 3.4, "away": 3.6}}
    assert s.put("pari", "A", "B", "2026-10-22", o1, ts="2026-10-22T08:00:00")
    assert not s.put("pari", "A", "B", "2026-10-22", o1, ts="2026-10-22T09:00:00")
    s.put("pari", "A", "B", "2026-10-22", {"1x2": {"home": 1.8, "draw": 3.6, "away": 4.4}},
          ts="2026-10-22T10:00:00")
    ts, first = s.first("pari", "A", "B", "2026-10-22")
    assert ts == "2026-10-22T08:00:00" and first == o1
    p = _implied(o1)
    assert set(p) == {"П1", "X", "П2"} and sum(p.values()) == pytest.approx(1)


def test_moneypuck_gsax(tmp_path):
    head = "playerId,season,name,team,position,situation,games_played,icetime,xGoals,goals\n"
    cur = head + "1,2026,Linus Ullmark,OTT,G,all,6,21600,15.0,10.0\n" \
                 "1,2026,Linus Ullmark,OTT,G,5on5,6,18000,9.0,7.0\n"
    prev = head + "1,2025,Linus Ullmark,OTT,G,all,40,144000,100.0,104.0\n"
    mp = MoneyPuck(str(tmp_path), get=lambda url: cur if "/2026/" in url else prev,
                   today=lambda: date(2026, 10, 22))
    g = mp.goalie("Linus Ullmark")
    assert g["gsax"] == 5.0 and g["gp"] == 6
    # (5 + 0.5·(−4)) / (360 + 0.5·2400) мин × 60
    assert g["gsax60"] == pytest.approx(3 / 1560 * 60, abs=0.01)
    assert mp.goalie("L. Ullmark") is not None and mp.goalie("Nobody Here") is None


def test_espn_soccer_fallback(tmp_path):
    from footy.data.results import Results

    class NoApi:
        def _api(self, path, params):
            return None
    sb = {"events": [{"id": "9", "date": "2026-10-20T19:00Z", "status": {"type": {"completed": True}},
                      "competitions": [{"competitors": [
                          {"homeAway": "home", "score": "2", "team": {"displayName": "Fenerbahce"}},
                          {"homeAway": "away", "score": "2", "team": {"displayName": "Slavia Prague"}}]}]}]}
    summ = {"boxscore": {"teams": [
        {"statistics": [{"name": "yellowCards", "displayValue": "3"}, {"name": "redCards", "displayValue": "0"},
                        {"name": "wonCorners", "displayValue": "3"}]},
        {"statistics": [{"name": "yellowCards", "displayValue": "1"}, {"name": "wonCorners", "displayValue": "5"}]}]}}

    def get(url, params):
        if "summary" in url:
            return summ
        return sb if "uefa.champions/" in url else {"events": []}
    r = Results(str(tmp_path), api=NoApi(), get=get, today=lambda: date(2026, 10, 22))
    day = r.football_any("2026-10-20")
    assert len(day) == 1 and day[0]["hg"] == 2 and day[0]["status"] == "FT"
    assert r.football_stats(day[0]["id"]) == {"yc": 4, "rc": 0, "corners": 8}


def test_youth_fixture_not_confused(db):
    picks.record_user(db, "21.10\nИнтер - Шахтёр: Ф1 -1.5 1.60\nсумма 100", today=date(2026, 10, 22))
    res = FakeRes(fb={"2026-10-21": [fx(1, "Inter U19", "Shakhtar Donetsk U19", 2, 0),
                                     fx(2, "Inter", "Shakhtar Donetsk", 1, 0)]})
    picks.grade(db, res, NOW)
    assert db.execute("SELECT result FROM picks").fetchone()[0] == 0.0


def test_nhl_russian_names():
    assert picks.settle_us("ТБ 6.5", "Миннесота", "Коламбус", 2, 1) == 0.0
    from footy.coupon import team_score
    assert team_score("Коламбус", "Columbus Blue Jackets") >= 0.9


def test_settle_us_team_total():
    assert picks.settle_us("Вегас ИТБ 2.5", "Сент-Луис", "Вегас", 2, 3) == 1.0
    assert picks.settle_us("Миннесота ИТБ 2.5", "Калгари", "Миннесота", 4, 2) == 0.0
