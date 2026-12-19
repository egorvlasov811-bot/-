import json
from datetime import datetime, timezone

from footy import hockey_journal as hj
from footy.data.goalies import Goalie, GoalieSource, parse_page
from footy.data.nhl import NhlGame
from footy.data.oddsapi import EventOdds
from footy.hockey_service import HockeyService, goalie_lines, render


def _page(rows):
    data = {"props": {"pageProps": {"data": rows}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


ROW = {"homeTeamName": "Washington Capitals", "awayTeamName": "New Jersey Devils",
       "homeGoalieName": "Charlie Lindgren", "homeGoalieSavePercentage": "0.898",
       "homeGoalieGoalsAgainstAvg": "3.05", "homeGoalieWins": 1, "homeGoalieLosses": 1,
       "homeGoalieOvertimeLosses": 0, "homeNewsStrengthName": "Confirmed",
       "awayGoalieName": "Jake Allen", "awayGoalieSavePercentage": "0.885",
       "awayGoalieWins": 3, "awayGoalieLosses": 1, "awayNewsStrengthName": None}


def test_parse_page_statuses_and_stats():
    pairs = parse_page(_page([ROW]))
    h, a = pairs[("Washington Capitals", "New Jersey Devils")]
    assert h.name == "Charlie Lindgren" and h.confirmed and h.sv == 0.898 and h.games == 2
    assert a.status == "projected" and not a.confirmed and a.games == 4
    assert parse_page("<html>нет данных</html>") == {}


def _game(gid=7, start="2026-10-17T23:00:00Z"):
    return NhlGame(gid, start[:10], start, "Washington Capitals", "New Jersey Devils",
                   "WSH", "NJD", "FUT")


class FakeData:
    def __init__(self, prev=(), finished=()):
        self.prev, self.finished = list(prev), list(finished)

    def day(self, d):
        return self.prev + self.finished


class FakeModel:
    def probs(self, home, away):
        return {"ml_home": 0.60, "ml_away": 0.40, "reg_home": 0.48, "reg_tie": 0.23,
                "reg_away": 0.29, "lam_home": 3.3, "lam_away": 2.7, "over_5.5": 0.57,
                "over_6.5": 0.40, "pl_home_m15": 0.30, "pl_away_m15": 0.15,
                "pl_home_p15": 0.85, "pl_away_p15": 0.70}


class FakeOdds:
    def __init__(self, home_price=1.80):
        self.home_price = home_price

    def events(self, sport, markets=""):
        return [EventOdds("Washington Capitals", "New Jersey Devils", "2026-10-17T23:00:00Z",
                          odds={"ml": {"home": self.home_price, "away": 2.30}},
                          fair={"ml": {"home": 1.75, "away": 2.25}},
                          avg={"ml": {"home": 1.72, "away": 2.20}})]


def _svc(pairs, prev=(), price=1.80, tmp_path=None):
    src = GoalieSource(directory=str(tmp_path), get=lambda url: _page(pairs))
    s = HockeyService(FakeOdds(price), data=FakeData(prev), goalies=src)
    s._model, s._model_day = FakeModel(), datetime.now(timezone.utc).date().isoformat()
    return s


def test_unconfirmed_goalie_lowers_confidence(tmp_path):
    row = dict(ROW, homeNewsStrengthName=None)
    v = _svc([row], tmp_path=tmp_path).analyze(_game())
    assert v.goalies[0].name == "Charlie Lindgren"
    (b, conf), = v.picks
    assert b.key == ("ml", "home") and conf.startswith("низкая") and "не подтверждён" in conf
    text = render(v)
    assert "Lindgren" in text and "Не все вратари подтверждены" in text


def test_confirmed_goalie_keeps_confidence_and_b2b(tmp_path):
    prev = [NhlGame(1, "2026-10-16", "2026-10-16T23:00:00Z", "Boston Bruins",
                    "New Jersey Devils", "BOS", "NJD", "OFF", 2, 1)]
    v = _svc([dict(ROW, awayNewsStrengthName="Confirmed")], prev=prev, price=1.85,
             tmp_path=tmp_path).analyze(_game())
    assert v.b2b == (False, True)
    (b, conf), = v.picks
    assert conf == "средняя"
    assert "вчера играли" in "\n".join(goalie_lines(v))


def test_no_goalie_info_message(tmp_path):
    v = _svc([], tmp_path=tmp_path).analyze(_game())
    assert v.goalies is None
    assert "ещё не известны" in render(v)
    assert all(c.startswith("низкая") for _, c in v.picks)


def test_settle_markets():
    assert hj.settle("ml", "home", "", 4, 3) == 1
    assert hj.settle("totals", "over", "5.5", 4, 2) == 1
    assert hj.settle("totals", "under", "5.5", 4, 2) == -1
    assert hj.settle("spreads", "home", "-1.5", 4, 2) == 1
    assert hj.settle("spreads", "away", "1.5", 4, 3) == 1
    assert hj.settle("spreads", "away", "1.5", 5, 3) == -1
    # целая линия точно в счёт — возврат, не проигрыш (19.12)
    assert hj.settle("totals", "over", "6", 4, 2) == 0
    assert hj.settle("totals", "under", "6", 4, 2) == 0
    assert hj.settle("spreads", "home", "-2", 4, 2) == 0


def test_journal_record_results_report_clv(tmp_path):
    db = hj.connect(str(tmp_path / "j.db"))
    g = _game()
    pairs = [dict(ROW, awayNewsStrengthName="Confirmed")]
    v1 = _svc(pairs, tmp_path=tmp_path).analyze(g)
    assert hj.record(db, v1, datetime(2026, 10, 17, 9, tzinfo=timezone.utc))
    # ближе к игре линия ушла в нашу сторону: честный кэф хозяев 1.75 -> 1.65
    v2 = _svc(pairs, price=1.70, tmp_path=tmp_path)
    v2.odds_provider.events = lambda sport, markets="": [EventOdds(
        "Washington Capitals", "New Jersey Devils", g.start,
        odds={"ml": {"home": 1.70, "away": 2.45}}, fair={"ml": {"home": 1.65, "away": 2.40}})]
    hj.record(db, v2.analyze(g), datetime(2026, 10, 17, 22, tzinfo=timezone.utc))
    done = hj.update_results(db, FakeData(finished=[NhlGame(
        7, g.date, g.start, g.home, g.away, "WSH", "NJD", "OFF", 4, 2, last_period="REG")]),
        now=datetime(2026, 10, 18, 6, tzinfo=timezone.utc))
    assert done == 1
    rep = hj.report(db)
    assert rep["matches"] == 1 and rep["picks"] == 1 and abs(rep["roi"] - 0.80) < 1e-9
    assert rep["clv_n"] == 1 and rep["clv_mean"] > 0
    assert "ЖУРНАЛ NHL" in hj.render_report(rep)
