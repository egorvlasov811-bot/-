import json
from datetime import datetime, timezone

from footy.data import rubk
from footy.service import ru_groups


def _line():
    return {
        "sports": [{"id": 1, "kind": "sport", "name": "Футбол"},
                   {"id": 50, "parentId": 1, "kind": "segment", "name": "Лига Чемпионов УЕФА"}],
        "events": [
            {"id": 10, "level": 1, "sportId": 50, "team1": "Ливерпуль", "team2": "Вильярреал",
             "startTime": 1792522800, "place": "line"},
            {"id": 11, "parentId": 10, "level": 2, "sportId": 50, "kind": 400200,
             "name": "желтые карты", "place": "line"},
            {"id": 12, "level": 1, "sportId": 50, "team1": "Live", "team2": "Game",
             "startTime": 1792522800, "place": "live"},
        ],
        "customFactors": [
            {"e": 10, "factors": [{"f": 921, "v": 1.5}, {"f": 922, "v": 4.7}, {"f": 923, "v": 6.1},
                                  {"f": 924, "v": 1.13}, {"f": 925, "v": 2.6},
                                  {"f": 1733, "v": 1.45, "pt": "2.5"}, {"f": 1734, "v": 2.6, "pt": "2.5"},
                                  {"f": 1815, "v": 1.45, "pt": "1.5"}, {"f": 1816, "v": 2.6, "pt": "1.5"},
                                  {"f": 1854, "v": 1.48, "pt": "0.5"}, {"f": 1871, "v": 2.5, "pt": "0.5"},
                                  {"f": 4241, "v": 1.55}, {"f": 4242, "v": 2.4}]},
            {"e": 11, "factors": [{"f": 1696, "v": 1.38, "pt": "2.5"}, {"f": 1697, "v": 2.8, "pt": "2.5"}]},
        ],
    }


def test_parse_pari_line():
    evs = rubk.parse_line(_line())
    assert len(evs) == 1                        # live и без кэфов — мимо
    o = evs[0].odds
    assert o["1x2"] == {"home": 1.5, "draw": 4.7, "away": 6.1}
    assert o["dc"]["X2"] == 2.6 and o["btts"] == {"yes": 1.55, "no": 2.4}
    assert o["totals"]["2.5"] == {"over": 1.45, "under": 2.6}
    assert o["team1"]["1.5"]["over"] == 1.45 and o["team2"]["0.5"]["over"] == 1.48
    assert o["cards"]["2.5"]["over"] == 1.38
    assert evs[0].start == datetime.fromtimestamp(1792522800, timezone.utc)


def test_find_by_russian_names_and_cache(tmp_path):
    calls = []

    def get(url):
        calls.append(url)
        if url.endswith("urls.json"):
            return json.dumps({"lineQueues": [["//line-a.example"]]}).encode()
        return json.dumps(_line()).encode()
    rb = rubk.RuBooks(["pari"], directory=str(tmp_path), ttl=300, get=get, clock=lambda: 1e12)
    p = rb.prices("Liverpool FC", "Villarreal CF", "2026-10-20T19:00:00Z")
    assert p["pari"]["1x2"]["home"] == 1.5
    assert "scopeMarket=2300" in calls[-1]
    rb.prices("Liverpool FC", "Villarreal CF", "2026-10-20T19:00:00Z")
    assert len(calls) == 2                      # второй раз — из кэша
    assert rb.prices("Arsenal FC", "Chelsea FC", "2026-10-20T19:00:00Z") == {}


def test_parse_marathon_pairs_price_before_key():
    def sel(key, price):
        return (f"<td data-sel='{{\"epr\":\"{price}\"}}'><span data-selection-key="
                f"\"1@{key}\">{price}</span></td>")
    page = "".join([sel("Match_Result.1", 1.5), sel("Match_Result.draw", 4.85),
                    sel("Match_Result.3", 6.3), sel("Result.AD", 2.71),
                    sel("Total_Goals2.Under_2.5", 2.69), sel("Total_Goals2.Over_2.5", 1.42),
                    sel("Total_Goals8.Under_3", 2.69), sel("Total_Goals8.Over_3", 2.12),
                    sel("Total_Goals_(Second_Team)4.Over_0.5", 1.43),
                    sel("Total_Goals_(Second_Team)4.Under_0.5", 2.62),
                    sel("ADD_5.Total_Yellow_Cards3.Over_2.5", 1.4),
                    sel("ADD_5.Total_Yellow_Cards3.Under_2.5", 2.6),
                    sel("Both_Teams_To_Score.yes", 1.56), sel("Both_Teams_To_Score.no", 2.27)])
    o = rubk.parse_marathon(page)
    assert o["1x2"] == {"home": 1.5, "draw": 4.85, "away": 6.3}
    assert o["dc"] == {"X2": 2.71}
    assert o["totals"] == {"2.5": {"under": 2.69, "over": 1.42}}   # целая 3 — мимо
    assert o["team2"]["0.5"] == {"over": 1.43, "under": 2.62}
    assert o["cards"]["2.5"]["over"] == 1.4 and o["btts"]["yes"] == 1.56


def test_price_for_rows_and_groups():
    o = rubk.parse_line(_line())[0].odds
    assert rubk.price_for(o, "1x2", "П1 Liverpool") == 1.5
    assert rubk.price_for(o, "dc", "X2") == 2.6
    assert rubk.price_for(o, "goals", "ТБ 2.5") == 1.45
    assert rubk.price_for(o, "btts", "Обе забьют — да") == 1.55
    assert rubk.price_for(o, "team", "ИТБ 0.5 Villarreal", side="away") == 1.48
    assert rubk.price_for(o, "cards", "ТБ 2.5 карт.") == 1.38
    rows = [{"ru": {"pari": 1.5, "fonbet": 1.5, "marathon": 1.52}},
            {"ru": {"pari": 2.0, "fonbet": 2.0, "marathon": 1.9}}]
    assert ru_groups(rows) == [["pari", "fonbet"], ["marathon"]]
