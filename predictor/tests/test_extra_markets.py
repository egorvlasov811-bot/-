"""Доп. рынки Pinnacle для премиум-кандидатов: парсинг _collect,
Shin-честная линия, цена Пари, триггер только по премиум-ноге."""
import sqlite3
import types

from footy import extra_markets as em
from footy.data import oddsapi


def test_collect_parses_new_markets():
    event = {"home_team": "H", "away_team": "A", "bookmakers": [{"key": "pinnacle", "markets": [
        {"key": "team_totals", "outcomes": [
            {"name": "H", "description": "Over", "point": 2.5, "price": 1.9},
            {"name": "H", "description": "Under", "point": 2.5, "price": 1.95},
            {"name": "A", "description": "Over", "point": 2.5, "price": 2.1},
            {"name": "A", "description": "Under", "point": 2.5, "price": 1.75}]},
        {"key": "totals_p1", "outcomes": [
            {"name": "Over", "point": 1.5, "price": 2.0},
            {"name": "Under", "point": 1.5, "price": 1.85}]},
        {"key": "spreads_p1", "outcomes": [
            {"name": "H", "point": -0.5, "price": 1.9},
            {"name": "A", "point": 0.5, "price": 1.95}]},
        {"key": "totals_h1", "outcomes": [
            {"name": "Over", "point": 109.5, "price": 1.9},
            {"name": "Under", "point": 109.5, "price": 1.95}]},
    ]}]}
    out = oddsapi._collect(event, "pinnacle")
    assert out["team1"]["2.5"]["over"] == 1.9
    assert out["team2"]["2.5"]["under"] == 1.75
    assert out["periods"]["1"]["1.5"]["over"] == 2.0
    assert out["pspreads"]["1"]["home"]["-0.5"] == 1.9
    assert out["periods"]["h1"]["109.5"]["under"] == 1.95


class _Provider:
    def __init__(self):
        self.calls = []

    def event_market(self, sport, event_id, market):
        self.calls.append(market)
        pin = {
            "team_totals": {"team1": {"2.5": {"over": 1.9, "under": 1.95}},
                            "team2": {"2.5": {"over": 2.1, "under": 1.75}}},
            "totals_p1": {"periods": {"1": {"1.5": {"over": 2.0, "under": 1.85}}}},
            "spreads_p1": {"pspreads": {"1": {"home": {"-0.5": 1.9},
                                               "away": {"0.5": 1.95}}}},
        }.get(market, {})
        return {"per_book": {"pinnacle": pin}}


def _view(prob=0.85, ru=1.5):
    return types.SimpleNamespace(
        bets=[types.SimpleNamespace(prob=prob, ru=ru)],
        game=types.SimpleNamespace(home="H", away="A", start="2026-12-17T00:00:00Z"),
        ru_odds={"pari": {"team1": {"2.5": {"over": 1.85}},
                          "periods": {"1": {"1.5": {"over": 1.95}}}}})


def test_collect_premium_only_and_ev(tmp_path):
    db = sqlite3.connect(str(tmp_path / "x.db"))
    db.row_factory = sqlite3.Row
    prov = _Provider()
    legs = em.collect(_view(), "hockey", prov, "ev1", db=db)
    assert len(prov.calls) == 5                      # все рынки запрошены
    by = {(l["market"], l["side"]): l for l in legs}
    tt = by[("team_totals", "team1_over")]
    assert tt["ru"] == 1.85 and tt["ev"] is not None
    assert 0.45 < tt["fair"] < 0.55                  # Shin по 1.9/1.95
    assert tt["label"] == "ИТБ H 2.5"
    p1 = by[("totals_p1", "over")]
    assert p1["ru"] == 1.95 and p1["label"] == "ТБ 1.5 (1-й период)"
    sp = by[("spreads_p1", "home")]
    assert sp["ru"] is None and sp["ev"] is None     # периодных фор у Пари нет
    n = db.execute("SELECT COUNT(*) FROM extra_lines").fetchone()[0]
    assert n == len(legs)

    # без премиум-ноги кредиты не тратятся
    prov2 = _Provider()
    assert em.collect(_view(prob=0.60), "hockey", prov2, "ev2", db=db) == []
    assert prov2.calls == []

    # for_match: только с ценой Пари, по убыванию EV
    fm = em.for_match(db, "H", "A")
    assert len(fm) == 2 and all(x["price"] for x in fm)
    assert fm[0]["ev"] >= fm[1]["ev"]


def test_collect_nba_halves(tmp_path):
    db = sqlite3.connect(str(tmp_path / "x.db"))
    db.row_factory = sqlite3.Row

    class P(_Provider):
        def event_market(self, sport, event_id, market):
            self.calls.append(market)
            if market == "totals_h1":
                return {"per_book": {"pinnacle": {
                    "periods": {"h1": {"109.5": {"over": 1.9, "under": 1.95}}}}}}
            return {"per_book": {"pinnacle": {}}}

    v = _view()
    v.ru_odds = {"pari": {"periods": {"h1": {"109.5": {"over": 1.92}}}}}
    legs = em.collect(v, "basketball", P(), "evN", db=db)
    assert any(l["market"] == "totals_h1" and l["label"] == "ТБ 109.5 (1-я половина)"
               for l in legs)
