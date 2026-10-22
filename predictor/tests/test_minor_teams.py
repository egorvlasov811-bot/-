import math
from datetime import date

from footy import euro, form
from footy import ratings as rt
from footy.data import history


NEW_CSV = (
    "﻿Country,League,Season,Date,Time,Home,Away,HG,AG,Res,PSCH,PSCD,PSCA\n"
    "Austria,Bundesliga,2025/2026,10/05/2026,16:00,Sturm Graz,Salzburg,1,1,D,2.5,3.4,2.8\n"
    "Austria,Bundesliga,2026/2027,18/10/2026,16:00,Sturm Graz,Grazer AK,6,1,H,1.9,3.6,3.8\n"
    "Austria,Bundesliga,2026/2027,25/09/2026,16:00,LASK,Sturm Graz,0,2,A,2.1,3.4,3.3\n"
).encode()


def test_download_new_format_splits_by_season(tmp_path):
    paths = history.download("AUT", ["2526", "2627"], str(tmp_path),
                             today=date(2026, 10, 22), get=lambda url: NEW_CSV)
    assert [p.split("/")[-1] for p in paths] == ["AUT_2526.csv", "AUT_2627.csv"]
    text = open(paths[1], encoding="utf-8").read()
    assert text.startswith("Date,HomeTeam,AwayTeam,FTHG,FTAG") and "Grazer AK" in text
    assert history.league("AUT").name.startswith("Австрия")


def test_team_form_from_local_csv(tmp_path):
    history.download("AUT", history.recent_seasons(2, date(2026, 10, 22)), str(tmp_path),
                     today=date(2026, 10, 22), get=lambda url: NEW_CSV)
    form._index.cache_clear()
    f = form.team_form("SK Sturm Graz", directory=str(tmp_path))
    assert f["league"] == "AUT" and f["marks"].endswith("ВВ") and f["last"][0]["gf"] == 6
    assert form.team_form("Nobody FC", directory=str(tmp_path)) is None


def _model():
    ms = []
    teams = [("Big", 1850), ("Mid", 1700), ("Low", 1550)]
    for k in range(12):
        for (h, _), (a, _) in [(teams[0], teams[1]), (teams[1], teams[2]), (teams[2], teams[0])]:
            ms.append(euro.EuroMatch(f"2026-0{1 + k % 9}-1{k % 9}", h, a,
                                     {"Big": 3, "Mid": 1, "Low": 0}[h], {"Big": 2, "Mid": 1, "Low": 0}[a]))
    country = {"Big": "England", "Mid": "Spain", "Low": "Italy"}
    return euro.EuroModel(ms, country, {}, ref_date="2026-10-01"), dict(teams)


def test_register_unknown_club_by_elo():
    m, elos = _model()
    # мало клубов для регрессии — без ClubElo-связи
    m.fit_elo(lambda t: elos.get(t), min_games=6)
    assert m._elo_coef is None
    m._elo_coef = (0.0, 0.2, 0.0, -0.2, 20)          # сильнее Elo -> лучше атака/оборона
    assert m.register("Big", 1850) == "cl"
    assert m.register("Strong Newcomer", 1800) == "elo"
    assert m.register("Weak Newcomer", 1400) == "elo"
    s, w = m.book.teams["Strong Newcomer"], m.book.teams["Weak Newcomer"]
    assert s.attack > w.attack and s.defense < w.defense
    assert m.register("No Data FC", None) is None
    lh, la = m.expected_goals("Strong Newcomer", "Weak Newcomer")
    assert lh > la
