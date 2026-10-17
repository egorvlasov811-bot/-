import json
from datetime import date, datetime, timezone

from footy.data import lineups as lu
from footy.service import lineup_lines, min_price_lines
from footy.value import min_price


def _row(name, pos="FW", time=90, xg=0.0, xa=0.0):
    return {"player": name, "position": pos, "time": str(time), "xG": str(xg), "xA": str(xa)}


def test_min_price():
    assert min_price(0.5) == 2.02
    assert min_price(0.34) == 2.98
    assert min_price(0.5, edge=0) == 2.0
    assert min_price(0) == float("inf")


def test_same_player_initials_and_accents():
    assert lu.same_player("K. Kvaratskhelia", "Khvicha Kvaratskhelia")
    assert lu.same_player("F. Jörgensen", "Filip Jorgensen")
    assert lu.same_player("Ferran Torres", "Ferrán Torres")
    assert lu.same_player("W. Zaïre-Emery", "Warren Zaïre-Emery")
    assert not lu.same_player("L. Digne", "Achraf Hakimi")


def test_regulars_from_rosters_by_starts():
    core = [_row(f"Player{i}") for i in range(10)]
    rosters = [core + [_row("Star", xg=1.0)] for _ in range(3)]
    rosters += [core + [_row("Rotated", xg=0.2), _row("Star", pos="Sub", time=20)]
                for _ in range(2)]
    regs = lu.regulars_from_rosters(rosters)
    names = [r.name for r in regs]
    assert "Star" in names and "Rotated" not in names    # 2 старта из 5 — не основа
    star = next(r for r in regs if r.name == "Star")
    assert abs(star.share - 3.0 / 3.4) < 1e-9


def test_side_lineup_missing_and_rotation():
    regs = [lu.Regular("Khvicha Kvaratskhelia", 450, 0.3), lu.Regular("Vitinha", 450, 0.1),
            lu.Regular("Marquinhos", 450, 0.05), lu.Regular("Joao Neves", 450, 0.05)]
    xi = ["K. Kvaratskhelia", "João Neves", "L. Digne"]
    s = lu.SideLineup("PSG", xi, known=True, missing=lu.compare(xi, regs))
    assert [m.name for m in s.missing] == ["Vitinha", "Marquinhos"]
    assert not s.rotation
    assert abs(s.attack_multiplier() - (1 - 0.5 * 0.15)) < 1e-9
    s.missing.append(lu.Regular("X", 1, 0.0))
    assert s.rotation


def test_lineup_source_find_and_lineup(tmp_path):
    calls = []

    def get(url, headers, params):
        calls.append(url)
        if url.endswith("/fixtures"):
            return {"errors": [], "response": [{
                "fixture": {"id": 7, "date": "2026-10-17T15:15:00+00:00"},
                "teams": {"home": {"id": 1, "name": "Strasbourg"},
                          "away": {"id": 2, "name": "Paris Saint Germain"}}}]}
        return {"errors": [], "response": [
            {"team": {"id": 2, "name": "Paris Saint Germain"},
             "startXI": [{"player": {"name": "K. Kvaratskhelia"}}]},
            {"team": {"id": 1, "name": "Strasbourg"},
             "startXI": [{"player": {"name": "Oso"}}]}]}

    class Book:
        def regulars(self, team):
            if "Paris" in team:
                return [lu.Regular("Khvicha Kvaratskhelia", 1, 0.2), lu.Regular("Vitinha", 1, 0.1)]
            return []

    src = lu.LineupSource(key="k", directory=str(tmp_path), get=get,
                          clock=lambda: datetime(2026, 10, 17, 14, tzinfo=timezone.utc).timestamp(),
                          players=Book())
    res = src.for_match("RC Strasbourg Alsace", "Paris Saint-Germain FC", "2026-10-17T15:15:00Z")
    assert res["home"].xi == ["Oso"] and not res["home"].known
    assert [m.name for m in res["away"].missing] == ["Vitinha"]
    # второй раз — из кэша на диске, без запросов
    n = len(calls)
    src.for_match("RC Strasbourg Alsace", "Paris Saint-Germain FC", "2026-10-17T15:15:00Z")
    assert len(calls) == n
    assert json.load(open(tmp_path / "usage.json")) == {"2026-10-17": 2}


def test_lineup_source_empty_is_rechecked_later(tmp_path):
    now = [datetime(2026, 10, 17, 13, tzinfo=timezone.utc).timestamp()]
    calls = []

    def get(url, headers, params):
        calls.append(url)
        if url.endswith("/fixtures"):
            return {"errors": [], "response": [{
                "fixture": {"id": 7, "date": "x"},
                "teams": {"home": {"id": 1, "name": "Bologna"}, "away": {"id": 2, "name": "Inter"}}}]}
        return {"errors": [], "response": []}

    src = lu.LineupSource(key="k", directory=str(tmp_path), get=get, clock=lambda: now[0])
    assert src.for_match("Bologna FC 1909", "FC Internazionale Milano", "2026-10-17T16:00:00Z") is None
    assert src.for_match("Bologna FC 1909", "FC Internazionale Milano", "2026-10-17T16:00:00Z") is None
    assert len(calls) == 2                 # день + один пустой состав
    now[0] += lu.EMPTY_TTL + 1
    src.for_match("Bologna FC 1909", "FC Internazionale Milano", "2026-10-17T16:00:00Z")
    assert len(calls) == 3


def test_budget_blocks_requests(tmp_path):
    (tmp_path / "usage.json").write_text(json.dumps({"2026-10-17": lu.DAILY_BUDGET}))
    src = lu.LineupSource(key="k", directory=str(tmp_path),
                          get=lambda *a: (_ for _ in ()).throw(AssertionError("no call")),
                          clock=lambda: datetime(2026, 10, 17, 13, tzinfo=timezone.utc).timestamp())
    assert src.fixtures_on("2026-10-17") == []


def test_text_blocks():
    d = {"home": "A", "away": "B", "1x2": {"home": 0.5, "draw": 0.25, "away": 0.25},
         "double_chance": {"1X": 0.75, "12": 0.75, "X2": 0.5},
         "totals": {"2.5": {"over": 0.6, "under": 0.4}}, "btts": {"yes": 0.55},
         "lineups": {"confirmed": True,
                     "home": {"known": True, "missing": [], "rotation": False},
                     "away": {"known": True, "rotation": True,
                              "missing": [{"name": "Vitinha", "share": 0.12}]}}}
    txt = "\n".join(min_price_lines(d) + lineup_lines(d))
    assert "П1 2.02" in txt and "ТБ2.5 1.69" in txt and "да 1.84" in txt
    assert "A: основа на месте" in txt
    assert "Vitinha (12% атаки)" in txt and "ротация" in txt
    assert lineup_lines({"lineups": {"pending": True}})[0].startswith("📋 Составы ещё")
    assert lineup_lines({}) == []
