"""Периодные ИТБ в снимочном бэктесте: extra_lines (team_totals_p1/p2) против
голов по командам и периодам (nhl_results.hp1/ap1/…); значимо при n≥30."""
from datetime import datetime, timedelta, timezone

from footy import hockey_journal as hj, line_backtest as lb
from footy.data.nhl import _team_period_goals, parse_games

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def test_team_period_goals_parse():
    g = {"goals": [
        {"teamAbbrev": "BOS", "periodDescriptor": {"number": 1}},
        {"teamAbbrev": "BOS", "periodDescriptor": {"number": 1}},
        {"teamAbbrev": "TOR", "periodDescriptor": {"number": 2}},
        {"teamAbbrev": "BOS", "periodDescriptor": {"number": 3}},
        {"teamAbbrev": "XXX", "periodDescriptor": {"number": 1}},   # чужая — мимо
    ]}
    assert _team_period_goals(g, "BOS", "TOR") == (2, 0, 0, 1, 1, 0)
    assert _team_period_goals({}, "BOS", "TOR") == ()
    games = parse_games({"games": [{
        "id": 1, "startTimeUTC": "2026-12-17T00:00:00Z", "gameState": "OFF",
        "homeTeam": {"abbrev": "BOS", "score": 3}, "awayTeam": {"abbrev": "TOR", "score": 1},
        "goals": [{"teamAbbrev": "BOS", "periodDescriptor": {"number": 1}}]}]})
    assert games[0].team_period_goals == (1, 0, 0, 0, 0, 0)


def test_outcome_period_team_totals():
    tp = (2, 0, 1, 1, 0, 2)
    assert hj.outcome("team_totals_p1", "team1_over", "1.5", 3, 1, "REG",
                      team_periods=tp) == 1
    assert hj.outcome("team_totals_p1", "team2_over", "0.5", 3, 1, "REG",
                      team_periods=tp) == -1
    assert hj.outcome("team_totals_p2", "team1_over", "1.5", 3, 1, "REG",
                      team_periods=tp) == -1
    assert hj.outcome("team_totals_p2", "team2_under", "1.5", 3, 1, "REG",
                      team_periods=tp) == 1
    assert hj.outcome("team_totals_p1", "team1_over", "1.5", 3, 1, "REG") is None


def _seed(db, n, hp1=2):
    for i in range(n):
        start = (NOW + timedelta(hours=i + 1)).isoformat().replace("+00:00", "Z")
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)", (i + 1, NOW.isoformat(), i + 1,
                                            f"H{i}", f"A{i}", start))
        db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, "
                   "point, fair, ru, ev, home, away, start) VALUES "
                   "('hockey',?,?,?,?,?,?,?,?,?,?,?)",
                   (f"ev{i}", NOW.isoformat(), "team_totals_p1", "team1_over", "1.5",
                    0.60, 1.7, 0.02, f"H{i}", f"A{i}", start))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, hp1, ap1) "
                   "VALUES (?,?,?,?,?,?)", (i + 1, 3, 1, "REG", hp1, 0))
    db.commit()


def test_period_team_report_significant_and_small_n(tmp_path):
    db = hj.connect(str(tmp_path / "bt.db"))
    _seed(db, 32)
    rep = lb.run(db, days=30, sport="nhl", now=NOW)
    by = {c["label"]: c for c in rep["period_teams"]}
    c = by["ИТБ хозяев 1-й период"]
    assert c["n"] == 32 and c["decided"] == 32
    assert abs(c["model"] - 0.60) < 1e-9
    assert abs(c["market"] - 1 / 1.7) < 1e-9
    assert c["fact"] == 1.0                       # hp1=2 > 1.5 во всех матчах
    text = lb.render(rep)
    assert "ИТБ хозяев 1-й период: модель 0.600, рынок 0.588, факт 1.000 · 32 матчей." in text
    assert "ИТБ гостей 1-й период: недостаточно данных (N=0)" in text
    # n < 30 — недостаточно данных даже при известном факте
    db2 = hj.connect(str(tmp_path / "bt2.db"))
    _seed(db2, 5, hp1=0)
    rep2 = lb.run(db2, days=30, sport="nhl", now=NOW)
    assert "ИТБ хозяев 1-й период: недостаточно данных (N=5)" in lb.render(rep2)
    # NBA — периодный блок не считается
    from footy import basketball_journal as bj
    bj.connect(str(tmp_path / "bt2.db")).close()
    assert lb.run(db2, days=30, sport="nba", now=NOW)["period_teams"] == []
