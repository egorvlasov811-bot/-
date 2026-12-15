import math
from datetime import datetime, timezone
from types import SimpleNamespace

from footy.data import rubk
from footy import us_ru
from footy.hockey_service import HockeyService


def _ev(eid, kind=1, parent=None, sport=20, name="НХЛ.Регулярный чемпионат",
        team1="Alpha", team2="Beta"):
    e = {"id": eid, "level": 1, "place": "line", "kind": kind, "sportId": sport,
         "team1": team1, "team2": team2, "startTime": 1768000000}
    if parent:
        e["parentId"] = parent
        e["name"] = name
    return e


def test_parse_us_periods_attached():
    data = {
        "sports": [{"id": 20, "name": "НХЛ.Регулярный чемпионат", "parentId": 2}],
        "events": [
            _ev(100, kind=1),
            dict(_ev(101, kind=100101, parent=100, name="1-й период"), level=2, team1=None),
            dict(_ev(102, kind=100102, parent=100, name="2-й период"), level=2, team1=None),
        ],
        "customFactors": [
            {"e": 100, "factors": [
                {"f": 921, "v": 2.0}, {"f": 922, "v": 3.9}, {"f": 923, "v": 3.3}]},
            {"e": 101, "factors": [{"f": 1696, "v": 1.12, "pt": "0.5"},
                                  {"f": 1697, "v": 5.2, "pt": "0.5"}]},
            {"e": 102, "factors": [{"f": 1696, "v": 1.15, "pt": "0.5"},
                                  {"f": 1697, "v": 4.8, "pt": "0.5"}]},
        ],
        "eventBlocks": [],
    }
    out = rubk.parse_us(data)
    g = out["hockey"][0]
    assert g.odds["periods"]["1"]["0.5"] == {"over": 1.12, "under": 5.2}
    assert g.odds["periods"]["2"]["0.5"]["over"] == 1.15
    assert "basketball" in out and out["basketball"] == []


def test_us_ru_price_ptot():
    odds = {"periods": {"1": {"0.5": {"over": 1.12, "under": 5.2}}}}
    b = SimpleNamespace(key=("ptot", "1", "over", "0.5"))
    assert us_ru._price(odds, b.key) == 1.12
    b2 = SimpleNamespace(key=("ptot", "3", "under", "0.5"))
    assert us_ru._price(odds, b2.key) is None


def test_period_bet_probability_poisson():
    """ТБ 0.5 периода: P = 1 − e^(−λ·доля); при λ периода 0.9 → ~59%."""
    v = SimpleNamespace(model={"lam_home": 1.7, "lam_away": 2.2}, reg_lams=None,
                        ru_odds={"pari": {"periods": {"1": {"0.5": {"over": 1.65}}}}},
                        bets=[], game=SimpleNamespace(start="2026-12-16T00:00:00Z"))
    svc = HockeyService(data=SimpleNamespace(dir="hist"))
    import footy.hockey_service as hs
    old = dict(hs._PERIOD_SHARE)
    hs._PERIOD_SHARE.update({1: 1 / 3, 2: 1 / 3, 3: 1 / 3})
    try:
        svc._period_bets(v)
    finally:
        hs._PERIOD_SHARE.clear()
        hs._PERIOD_SHARE.update(old)
    b = v.bets[0]
    lam_p = (1.7 + 2.2) / 3
    assert abs(b.prob - (1 - math.exp(-lam_p))) < 1e-9
    assert b.key == ("ptot", "1", "over", "0.5") and b.ru == 1.65


def test_dashboard_markets_and_selections(tmp_path):
    from footy import picks, dashboard
    db = picks.connect(str(tmp_path / "t.db"))
    for i, (res, price, prob) in enumerate([(1, 1.8, 0.6), (1, 1.7, 0.62), (0, 1.9, 0.5)]):
        pid = picks.add_pick(db, source="user", sport="hockey", home="H", away="A",
                             kickoff="2026-12-15T00:00:00Z", bet=f"ТБ 5.5 с ОТ {i}",
                             prob=prob, price=price)
        db.execute("UPDATE picks SET result=? WHERE id=?", (res, pid))
    db.commit()
    ms = dashboard._markets(db)
    assert ms and len(ms) == 1 and ms[0]["w"] == 2 and ms[0]["l"] == 1
    assert ms[0]["pnl"] == (1.8 - 1) + (1.7 - 1) - 1


def test_parse_games_period_goals():
    from footy.data.nhl import parse_games
    day = {"games": [{
        "id": 1, "startTimeUTC": "2026-12-14T00:00:00Z",
        "homeTeam": {"abbrev": "OTT", "placeName": {"default": "Ottawa"},
                     "commonName": {"default": "Senators"}},
        "awayTeam": {"abbrev": "BUF", "placeName": {"default": "Buffalo"},
                     "commonName": {"default": "Sabres"}},
        "gameState": "OFF", "gameType": 2, "homeTeam.score": None,
        "goals": [
            {"periodDescriptor": {"number": 1}},
            {"periodDescriptor": {"number": 1}},
            {"periodDescriptor": {"number": 3}},
            {"periodDescriptor": {"number": 4, "periodType": "OT"}},
        ],
    }]}
    g = parse_games(day)[0]
    assert g.period_goals == (2, 0, 1)


def test_outcome_ptot():
    from footy import hockey_journal as hj
    assert hj.outcome("ptot", "1_over", "0.5", 3, 2, "REG", (1, 0, 2)) == 1
    assert hj.outcome("ptot", "2_over", "0.5", 3, 2, "REG", (1, 0, 2)) == -1
    assert hj.outcome("ptot", "3_under", "0.5", 3, 2, "REG", (1, 0, 2)) == -1
    # нет данных по периодам — не рассчитать
    assert hj.outcome("ptot", "1_over", "0.5", 3, 2, "REG", (None, None, None)) is None


def test_journal_results_and_by_market_ptot(tmp_path):
    from datetime import datetime, timezone
    from footy import hockey_journal as hj
    from footy.data.nhl import NhlGame

    class FakeData:
        def day(self, d):
            return [NhlGame(7, "2026-12-14", "2026-12-14T23:00:00Z",
                            "Ottawa Senators", "Buffalo Sabres", "OTT", "BUF",
                            "OFF", 3, 1, last_period="REG", period_goals=(1, 2, 0))]

    db = hj.connect(str(tmp_path / "p.db"))
    db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start, "
               "m_home, f_home, m_over55, g_home, g_away, g_confirmed) "
               "VALUES ('2026-12-14T10:00:00+00:00', 7, 'Ottawa Senators', "
               "'Buffalo Sabres', '2026-12-14T23:00:00Z', 0.6, 0.6, 0.55, NULL, NULL, 0)")
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
               "fair, best, ru) VALUES (1, 7, 'ptot', '2_over', '0.5', 0.75, NULL, 1.70)")
    db.commit()
    done = hj.update_results(db, FakeData(), now=datetime(2026, 12, 15, 6, tzinfo=timezone.utc))
    assert done == 1
    r = db.execute("SELECT p1, p2, p3 FROM nhl_results WHERE game_id=7").fetchone()
    assert tuple(r) == (1, 2, 0)
    ms = hj.by_market(db)
    assert "ptot" in ms and ms["ptot"]["n"] == 1 and ms["ptot"]["hit"] == 1.0
    assert ms["ptot"]["bets"] == 1 and abs(ms["ptot"]["roi"] - 0.70) < 1e-9
