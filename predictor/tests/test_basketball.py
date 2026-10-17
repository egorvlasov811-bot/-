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
