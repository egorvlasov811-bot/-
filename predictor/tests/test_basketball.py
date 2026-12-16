import random
from datetime import date, timedelta

from footy import basketball as bb
from footy.data.nba import NbaGame, american_to_decimal, parse_pickcenter, parse_scoreboard


def _season(n_days=120, seed=1):
    rnd = random.Random(seed)
    strength = {"Strong": 8.0, "Mid": 0.0, "Weak": -8.0, "Mid2": 1.0}
    teams = list(strength)
    out, gid = [], 0
    for day in range(n_days):
        d = (date(2025, 10, 20) + timedelta(days=day // 2)).isoformat()
        h, a = rnd.sample(teams, 2)
        m = strength[h] - strength[a] + 3 + rnd.gauss(0, 12)
        tot = 225 + rnd.gauss(0, 18)
        hs, as_ = round((tot + m) / 2), round((tot - m) / 2)
        if hs == as_:
            hs += 1
        gid += 1
        out.append(NbaGame(gid, d, d + "T00:00:00Z", h, a, h[:3], a[:3], "post", hs, as_))
    return out


def test_model_ranks_teams_and_home_court():
    games = _season(240)
    m = bb.NbaModel(games, "2026-12-31", bb.NbaParams(prior_games=2, half_life_days=1000))
    p = m.predict("Strong", "Weak")
    assert p["p_home"] > 0.8 and p["margin"] > 10
    assert m.hca > 0
    assert 8 < m.sigma < 18
    assert m.p_over(p, p["total"]) == 0.5 or abs(m.p_over(p, p["total"]) - 0.5) < 1e-9
    assert m.p_cover(p, -p["margin"]) == 0.5 or abs(m.p_cover(p, -p["margin"]) - 0.5) < 1e-9


def test_rest_flags_back_to_back():
    g1 = NbaGame(1, "2025-11-01", "2025-11-01T00:00:00Z", "A", "B", "A", "B", "post", 100, 90)
    g2 = NbaGame(2, "2025-11-02", "2025-11-02T00:00:00Z", "C", "A", "C", "A", "post", 100, 90)
    g3 = NbaGame(3, "2025-11-04", "2025-11-04T00:00:00Z", "B", "C", "B", "C", "post", 100, 90)
    r = bb.rest_flags([g1, g2, g3])
    assert r[2] == (False, True) and r[3] == (False, False)


def test_elo_and_walk_forward_runs():
    games = _season(240)
    rep = bb.walk_forward(games, "2025-12-01", bb.NbaParams(), lines={})
    assert rep["n"] > 50
    assert rep["logloss"]["model"] < 0.70


def test_parsers():
    assert american_to_decimal(-230) == 1 + 100 / 230
    assert american_to_decimal(190) == 2.9
    ln = parse_pickcenter({"pickcenter": [{"provider": {"name": "DK", "priority": 1},
                                           "spread": -5.5, "overUnder": 227.5,
                                           "homeTeamOdds": {"moneyLine": -230},
                                           "awayTeamOdds": {"moneyLine": 190}}]})
    assert ln.spread == -5.5 and ln.total == 227.5 and abs(ln.ml_away - 2.9) < 1e-9
    js = {"events": [{"id": "5", "date": "2026-01-15T19:00Z", "season": {"type": 2},
                      "competitions": [{"status": {"period": 5, "type": {"state": "post"}},
                                        "competitors": [
                                            {"homeAway": "home", "score": "118",
                                             "team": {"displayName": "Orlando Magic", "abbreviation": "ORL"}},
                                            {"homeAway": "away", "score": "111",
                                             "team": {"displayName": "Memphis Grizzlies", "abbreviation": "MEM"}}]}]}]}
    g, = parse_scoreboard(js)
    assert g.finished and g.periods == 5 and g.start == "2026-01-15T19:00:00Z" and g.hs == 118


def test_availability_star_absence_and_boxscore_parse():
    from footy.data.nba import PlayerLine, parse_boxscore
    av = bb.Availability(team_alpha=0.5, shrink=0.0)
    star, bench = PlayerLine("1", "Star", 36, 30.0, True), PlayerLine("2", "Bench", 15, 5.0, True)
    for _ in range(5):
        av.update("A", [star, bench])
    assert av.x("A", ["1", "2"]) > -1.0               # обычный состав — сдвига почти нет
    assert av.x("A", ["2"]) < -25                      # звезда пропускает — большой минус
    js = {"boxscore": {"players": [{"team": {"displayName": "A"}, "statistics": [{
        "keys": ["minutes", "points", "fieldGoalsMade-fieldGoalsAttempted",
                 "freeThrowsMade-freeThrowsAttempted", "assists"],
        "athletes": [{"athlete": {"id": 1, "displayName": "Star"}, "stats": ["30", "20", "8-15", "4-5", "5"]},
                     {"athlete": {"id": 2, "displayName": "Out"}, "didNotPlay": True, "stats": []}]}]}]}}
    rows = parse_boxscore(js)["A"]
    assert rows[0].played and rows[0].gmsc > 10 and not rows[1].played


def test_service_lineup_shift_and_picks():
    from footy.basketball_service import BasketballService, render
    from footy.data.nba import PlayerLine
    from footy.data.oddsapi import EventOdds

    av = bb.Availability(team_alpha=0.5, shrink=0.0)
    for _ in range(5):
        av.update("Home Team", [PlayerLine("1", "Star", 36, 30.0, True),
                                PlayerLine("2", "Role", 25, 8.0, True)])
    svc = BasketballService(get=lambda url: {"athletes": [{"id": "1"}, {"id": "2"}]})
    x, absent = svc.lineup_shift(av, "Home Team", "HOM", {"1": ("Star", "Out")})
    assert x < -25 and absent[0].name == "Star" and absent[0].play == 0
    x2, _ = svc.lineup_shift(av, "Home Team", "HOM", {})
    assert abs(x2) < 2

    g = NbaGame(9, "2026-10-21", "2026-10-21T23:00:00Z", "Home Team", "Away Team",
                "HOM", "AWY", "pre")

    class Odds:
        def events(self, sport, markets=""):
            return [EventOdds("Home Team", "Away Team", g.start,
                              odds={"ml": {"home": 1.95, "away": 2.0},
                                    "spreads": {"home": {"-1.5": 1.95}, "away": {"1.5": 1.9}},
                                    "totals": {"220.5": {"over": 1.9, "under": 1.9}}},
                              fair={"ml": {"home": 1.87, "away": 2.07},
                                    "spreads": {"home": {"-1.5": 1.95}, "away": {"1.5": 1.95}},
                                    "totals": {"220.5": {"over": 1.95, "under": 1.95}}})]

    class M:
        sigma, sigma_t = 12.0, 18.0
        def predict(self, h, a, bh=False, ba=False):
            return {"pts_home": 112, "pts_away": 110, "margin": 2.0, "total": 222,
                    "p_home": bb._phi(2 / 12), "sigma": 12.0, "sigma_t": 18.0}
        p_cover = bb.NbaModel.p_cover
        p_over = bb.NbaModel.p_over

    svc = BasketballService(Odds(), get=lambda url: {})
    svc._model, svc._av = M(), bb.Availability()
    svc._day = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).date().isoformat()
    v = svc.analyze(g)
    assert v.line["ml"]["home"] > 0.5 and v.line["spread"][0] == -1.5 and v.line["total"][0] == 220.5
    (b, conf), = [p for p in v.picks if p[0].key == ("ml", "home")]
    assert b.ev > 0.01 and conf.startswith("средняя")
    assert "Хоме Теам" in render(v)


def test_service_includes_alternate_lines():
    """Форы/тоталы за пределами бывшего 0.35–0.65 попадают в карточку для сверки с Пари."""
    from datetime import datetime, timezone
    from footy.basketball_service import BasketballService
    from footy.data.oddsapi import EventOdds

    g = NbaGame(10, "2026-10-21", "2026-10-21T23:00:00Z", "Home Team", "Away Team",
                "HOM", "AWY", "pre")

    class Odds:
        def events(self, sport, markets=""):
            return [EventOdds("Home Team", "Away Team", g.start,
                              odds={"ml": {"home": 1.95, "away": 2.0},
                                    "spreads": {"home": {"-1.5": 1.95, "-15.5": 1.3},
                                                "away": {"1.5": 1.9, "15.5": 3.9}},
                                    "totals": {"220.5": {"over": 1.9, "under": 1.9},
                                               "195.5": {"over": 1.3, "under": 3.2}}},
                              fair={"ml": {"home": 1.87, "away": 2.07},
                                    "spreads": {"home": {"-1.5": 1.95, "-15.5": 1.3},
                                                "away": {"1.5": 1.95, "15.5": 3.9}},
                                    "totals": {"220.5": {"over": 1.95, "under": 1.95},
                                               "195.5": {"over": 1.35, "under": 3.3}}})]

    class M:
        sigma, sigma_t = 12.0, 18.0
        def predict(self, h, a, bh=False, ba=False):
            return {"pts_home": 112, "pts_away": 110, "margin": 2.0, "total": 222,
                    "p_home": bb._phi(2 / 12), "sigma": 12.0, "sigma_t": 18.0}
        p_cover = bb.NbaModel.p_cover
        p_over = bb.NbaModel.p_over

    svc = BasketballService(Odds(), get=lambda url: {})
    svc._model, svc._av = M(), bb.Availability()
    svc._day = datetime.now(timezone.utc).date().isoformat()
    v = svc.analyze(g)
    keys = {b.key for b in v.bets}
    assert ("spreads", "home", "-15.5") in keys      # честный шанс 0.75 — раньше отсекалось
    assert ("totals", "over", "195.5") in keys       # честный шанс 0.71 — раньше отсекалось


def test_team_total_model_and_bets():
    """Инд. тоталы: модель (симметрия вокруг ожидаемых очков) + исходы из линий Пари."""
    from footy.basketball_service import BasketballService, BView
    games = _season(120)
    m = bb.NbaModel(games, "2026-03-01", bb.NbaParams(prior_games=2, half_life_days=1000))
    p = m.predict("Strong", "Weak")
    assert abs(m.p_team_over(p, p["pts_home"], "home") - 0.5) < 1e-9
    assert abs(m.p_team_over(p, p["pts_away"], "away") - 0.5) < 1e-9
    assert m.p_team_over(p, p["pts_home"] - 5, "home") > 0.5
    assert m.p_team_over(p, p["pts_away"] + 5, "away") < 0.5

    g = NbaGame(11, "2026-10-21", "2026-10-21T23:00:00Z", "Home Team", "Away Team",
                "HOM", "AWY", "pre")

    class M:
        def p_team_over(self, pred, line, side):
            return 0.6 if side == "home" else 0.4

    v = BView(g, {})
    v.ru_odds = {"pari": {"team1": {"115.5": {"over": 1.9, "under": 1.9}},
                          "team2": {"110.5": {"over": 1.9, "under": 1.9}}}}
    BasketballService()._team_total_bets(v, M(), g)
    keys = {b.key for b in v.bets}
    assert ("team", "home", "over", 115.5) in keys
    assert ("team", "away", "over", 110.5) in keys
    home_bet = next(b for b in v.bets if b.key[1] == "home")
    assert abs(home_bet.prob - 0.6) < 1e-9 and home_bet.best is None


def test_b2b_fixed_adjustment_and_rest_info():
    """ТЗ: b2b фиксирован — тотал матча −3, фора −1.5; rest_info считает дни."""
    games = _season(240)
    m = bb.NbaModel(games, "2026-12-31", bb.NbaParams(prior_games=2, half_life_days=1000))
    p0 = m.predict("Strong", "Weak")
    p1 = m.predict("Strong", "Weak", b2b_home=True)
    assert abs((p1["total"] - p0["total"]) + 3.0) < 1e-9      # тотал −3
    assert abs((p1["margin"] - p0["margin"]) + 1.5) < 1e-9      # фора −1.5
    p2 = m.predict("Strong", "Weak", b2b_away=True)
    assert abs((p2["total"] - p0["total"]) + 3.0) < 1e-9
    assert abs((p2["margin"] - p0["margin"]) - 1.5) < 1e-9
    g1 = NbaGame(1, "2025-11-01", "2025-11-01T00:00:00Z", "A", "B", "A", "B", "post", 100, 90)
    g2 = NbaGame(2, "2025-11-02", "2025-11-02T00:00:00Z", "C", "A", "C", "A", "post", 100, 90)
    g3 = NbaGame(3, "2025-11-05", "2025-11-05T00:00:00Z", "A", "D", "A", "D", "pre")
    r = bb.rest_info([g1, g2, g3])
    assert r[2][:2] == (False, True) and r[2][3] == 1     # A (гость) вчера играла
    assert r[3][2] == 3 and r[3][3] == 999                # A отдыхала 3 дня, D не играла


def test_playerline_usg_and_star_out_reduction():
    """ТЗ: usage proxy из боксскора; звезда (usg>25) out -> −(очки+передачи) тоталу."""
    from footy.data.nba import PlayerLine, parse_boxscore
    from footy.basketball_service import Absence, BasketballService
    js = {"boxscore": {"players": [{"team": {"displayName": "A"}, "statistics": [{
        "keys": ["minutes", "points", "assists", "fieldGoalsMade-fieldGoalsAttempted",
                 "freeThrowsMade-freeThrowsAttempted", "turnovers"],
        "athletes": [
            {"athlete": {"id": "1", "displayName": "Star"},
             "stats": ["35", "30", "9", "11-20", "8-10", "4"]},
            {"athlete": {"id": "2", "displayName": "Role"},
             "stats": ["30", "10", "2", "4-8", "2-2", "1"]},
            {"athlete": {"id": "3", "displayName": "Bench"},
             "stats": ["12", "4", "1", "2-4", "0-0", "1"]},
        ]}]}]}}
    bx = parse_boxscore(js)
    rows = {r.pid: r for r in bx["A"]}
    assert rows["1"].pts == 30 and rows["1"].ast == 9
    assert rows["1"].usg > 50            # 20 + 0.44·10 + 4 = 28.4 из ~44.6 командных
    assert rows["3"].usg < 15
    svc = BasketballService()
    svc._avg = {"1": (39.0, 28.4)}       # ср. очки+передачи, ср. usage
    red = svc._star_out_reduction([Absence("Star", "Out", 15.0, 0.0, "1"),
                                   Absence("Role", "Out", 5.0, 0.0, "2")])
    assert red == 39.0                   # только звезда со usage >25
    red2 = svc._star_out_reduction([Absence("Star", "Doubtful", 15.0, 0.25, "1")])
    assert red2 == 0.0                   # не точный out — без поправки


def test_schedule_density_flags_third_game_in_four_nights():
    """ТЗ: 3-й матч за 4 ночи -> плотный календарь (тотал команды −5%)."""
    g = [NbaGame(1, "2025-11-01", "2025-11-01T00:00:00Z", "A", "B", "A", "B", "post", 100, 90),
         NbaGame(2, "2025-11-02", "2025-11-02T00:00:00Z", "A", "C", "A", "C", "post", 100, 90),
         NbaGame(3, "2025-11-04", "2025-11-04T00:00:00Z", "A", "D", "A", "D", "post", 100, 90),
         NbaGame(4, "2025-11-01", "2025-11-01T00:00:00Z", "E", "C", "E", "C", "post", 100, 90)]
    dens = bb.schedule_density(g)
    assert date(2025, 11, 4) in dens.get("A", set())      # 3 матча за 4 ночи
    assert date(2025, 11, 1) not in dens.get("A", set())  # первый — не плотный
    assert "C" not in dens                                # 2 игры за 4 ночи — норма
    assert "B" not in dens and "D" not in dens and "E" not in dens
