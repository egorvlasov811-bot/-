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
    assert len(prov.calls) == 7                      # все рынки запрошены (вкл. team_totals_p1/p2)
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

    # без премиум-ноги: только периодные ИТБ p1/p2 для всех матчей NHL
    prov2 = _Provider()
    assert em.collect(_view(prob=0.60), "hockey", prov2, "ev2", db=db) == []
    assert prov2.calls == ["team_totals_p1", "team_totals_p2"]

    # for_match: EV седа отрицательный — фильтр коридор 1.2–1.8 / EV ≥ +1% не пускает
    fm = em.for_match(db, "H", "A")
    assert fm == {"legs": [], "exotic": []}


def test_collect_non_premium_nhl_gets_period_team_totals(tmp_path):
    """Все матчи NHL (не только премиум): периодные ИТБ p1/p2 пишутся в
    extra_lines; остальные 5 рынков не запрашиваются. NBA без премиум — 0."""
    db = sqlite3.connect(str(tmp_path / "np.db"))
    db.row_factory = sqlite3.Row

    class P:
        def __init__(self):
            self.calls = []

        def event_market(self, sport, eid, market):
            self.calls.append(market)
            if market in ("team_totals_p1", "team_totals_p2"):
                p = market[-1]
                return {"per_book": {"pinnacle": {"pteam": {
                    p: {"team1": {"1.5": {"over": 1.65, "under": 2.3}},
                        "team2": {"1.5": {"over": 2.1, "under": 1.75}}}}}}}
            return {"per_book": {"pinnacle": {}}}

    v = _view(prob=0.60, ru=1.9)          # не премиум
    v.ru_odds = {"pari": {"pteam": {"1": {"team1": {"1.5": {"over": 1.72}}}}}}
    prov = P()
    legs = em.collect(v, "hockey", prov, "evNP", db=db)
    assert prov.calls == ["team_totals_p1", "team_totals_p2"]
    assert any(l["market"] == "team_totals_p1" and l["side"] == "team1_over"
               and l["ru"] == 1.72 for l in legs)
    n = db.execute("SELECT COUNT(*) FROM extra_lines WHERE market='team_totals_p1'")\
        .fetchone()[0]
    assert n >= 1
    # NBA без премиум-ноги — кредиты не тратятся
    prov2 = P()
    assert em.collect(v, "basketball", prov2, "evNBA", db=db) == []
    assert prov2.calls == []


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


def test_collect_parses_period_team_totals():
    event = {"home_team": "H", "away_team": "A", "bookmakers": [{"key": "pinnacle", "markets": [
        {"key": "team_totals_p1", "outcomes": [
            {"name": "H", "description": "Over", "point": 0.5, "price": 1.65},
            {"name": "H", "description": "Under", "point": 0.5, "price": 2.3}]}]}]}
    out = oddsapi._collect(event, "pinnacle")
    assert out["pteam"]["1"]["team1"]["0.5"]["over"] == 1.65
    assert out["pteam"]["1"]["team1"]["0.5"]["under"] == 2.3


def test_collect_period_team_totals_swapped_format():
    """team_totals_p1: name=Over/Under, description=команда (перевёрнуто
    относительно team_totals) — парсер принимает оба формата."""
    event = {"home_team": "H", "away_team": "A", "bookmakers": [{"key": "pinnacle", "markets": [
        {"key": "team_totals_p1", "outcomes": [
            {"name": "Over", "description": "H", "point": 1.5, "price": 2.72},
            {"name": "Under", "description": "H", "point": 1.5, "price": 1.47},
            {"name": "Over", "description": "A", "point": 0.5, "price": 1.64},
            {"name": "Under", "description": "A", "point": 0.5, "price": 2.28}]}]}]}
    out = oddsapi._collect(event, "pinnacle")
    assert out["pteam"]["1"]["team1"]["1.5"]["over"] == 2.72
    assert out["pteam"]["1"]["team2"]["0.5"]["under"] == 2.28


def test_period_team_total_ev_and_exotic_spread(tmp_path):
    """ИТБ 0.5 в 1-м периоде: Pinnacle Shin + цена Пари → реальный EV;
    периодная фора −1.5 за 2.40 вне коридора → экзотика, не в основной выдаче."""
    db = sqlite3.connect(str(tmp_path / "x.db"))
    db.row_factory = sqlite3.Row

    class P:
        def event_market(self, sport, eid, market):
            if market == "team_totals_p1":
                return {"per_book": {"pinnacle": {"pteam": {
                    "1": {"team1": {"0.5": {"over": 1.65, "under": 2.3}}}}}}}
            if market == "spreads_p1":
                return {"per_book": {"pinnacle": {"pspreads": {
                    "1": {"home": {"-1.5": 2.4}, "away": {"1.5": 1.6}}}}}}
            return {"per_book": {"pinnacle": {}}}

    v = _view()
    v.ru_odds = {"pari": {"pteam": {"1": {"team1": {"0.5": {"over": 1.75}}}},
                          "pspreads": {"1": {"home": {"-1.5": 2.4}}}}}
    legs = em.collect(v, "hockey", P(), "evP", db=db)
    itb = next(l for l in legs if l["market"] == "team_totals_p1" and l["side"] == "team1_over")
    assert itb["label"] == "ИТБ H 0.5 (1-й период)"
    assert itb["ru"] == 1.75 and itb["ev"] > 0.01      # Shin fair ~0.59 × 1.75
    fm = em.for_match(db, "H", "A")
    assert any(x["label"] == "ИТБ H 0.5 (1-й период)" for x in fm["legs"])
    assert all(1.2 <= x["price"] <= 1.8 and x["ev"] >= 0.01 for x in fm["legs"])
    assert any("Фора H -1.5" in x["label"] for x in fm["exotic"])
    assert not any(x["market"].startswith("spreads") for x in fm["legs"])


def test_rubk_parse_us_period_team_and_spreads():
    """Пари/Фонбет: дочерние события периодов несут тоталы, ИТБ и форы."""
    from datetime import datetime, timezone
    from footy.data import rubk
    from footy import us_ru
    ts = int(datetime(2026, 12, 17, 0, 30, tzinfo=timezone.utc).timestamp())
    data = {"sports": [{"id": 20, "parentId": rubk.HOCKEY, "name": "НХЛ. Регулярка"}],
            "events": [
                {"id": 100, "level": 1, "place": "line", "sportId": 20, "kind": 1,
                 "team1": "Филадельфия", "team2": "Рейнджерс", "startTime": ts},
                {"id": 101, "kind": 100101, "parentId": 100}],
            "customFactors": [
                {"e": 100, "factors": [{"f": 7035, "v": 2.1}, {"f": 7036, "v": 1.75}]},
                {"e": 101, "factors": [
                    {"f": 930, "v": 2.0, "pt": 1.5}, {"f": 931, "v": 1.8, "pt": 1.5},
                    {"f": 1809, "v": 1.7, "pt": 0.5}, {"f": 1810, "v": 2.1, "pt": 0.5},
                    {"f": 910, "v": 1.73, "pt": 0}, {"f": 912, "v": 2.0, "pt": 0}]}]}
    o = rubk.parse_us(data)["hockey"][0].odds
    assert o["periods"]["1"]["1.5"]["over"] == 2.0
    assert o["pteam"]["1"]["team1"]["0.5"]["over"] == 1.7
    assert o["pspreads"]["1"]["home"]["0"] == 1.73
    assert o["periods_eid"]["1"] == 101
    assert us_ru._price(o, ("pteam", "1", "home", "over", "0.5")) == 1.7
    assert us_ru._price(o, ("psp", "1", "home", "0")) == 1.73


def test_fonbet_period_team_totals_from_painting(tmp_path, monkeypatch):
    """Fonbet: ИТБ периодов нет в линии, есть в росписи дочернего события —
    добираем бесплатно, только p1/p2, без повторных запросов."""
    from footy.data.rubk import RuBooks
    rb = RuBooks(books=["fonbet"], directory=str(tmp_path), get=lambda url: b"{}")
    odds = {"eid": 100, "periods_eid": {"1": 101, "2": 102, "3": 103}}
    calls = []

    def fake_factors(book, eid):
        calls.append(eid)
        return {1809: {"v": 1.5, "pt": 0.5}, 1810: {"v": 2.4, "pt": 0.5},
                1854: {"v": 1.6, "pt": 0.5}, 1871: {"v": 2.2, "pt": 0.5}}

    monkeypatch.setattr(rb, "event_factors", fake_factors)
    rb._add_period_team_totals("fonbet", odds)
    assert odds["pteam"]["1"]["team1"]["0.5"]["over"] == 1.5
    assert odds["pteam"]["2"]["team2"]["0.5"]["under"] == 2.2
    assert calls == [101, 102]                     # p3 не нужен доп. рынкам
    rb._add_period_team_totals("fonbet", odds)     # уже есть — запросов нет
    assert calls == [101, 102]


def test_line_shopping_max_and_missing_book(tmp_path):
    """Line-shopping: максимум из Пари/Фонбет/Марафон; отсутствие рынка у
    конторы — прочерк (None), EV не обнуляется."""
    class P:
        def event_market(self, sport, eid, market):
            if market == "team_totals_p1":
                return {"per_book": {"pinnacle": {"pteam": {
                    "1": {"team1": {"0.5": {"over": 1.65, "under": 2.3}}}}}}}
            return {"per_book": {"pinnacle": {}}}

    db = sqlite3.connect(str(tmp_path / "a.db"))
    db.row_factory = sqlite3.Row
    v = _view()
    v.ru_odds = {"pari": {"pteam": {"1": {"team1": {"0.5": {"over": 1.70}}}}},
                 "fonbet": {"pteam": {"1": {"team1": {"0.5": {"over": 1.78}}}}},
                 "marathon": {"pteam": {"1": {"team1": {"0.5": {"over": 1.72}}}}}}
    legs = em.collect(v, "hockey", P(), "evS", db=db)
    itb = next(l for l in legs if l["side"] == "team1_over")
    assert itb["ru"] == 1.78 and itb["best_book"] == "fonbet"
    assert itb["prices"] == {"pari": 1.70, "fonbet": 1.78, "marathon": 1.72}
    x = em.for_match(db, "H", "A")["legs"][0]
    assert x["best_price"] == 1.78 and x["best_book"] == "fonbet"
    assert (x["pari"], x["fonbet"], x["marathon"]) == (1.70, 1.78, 1.72)
    assert x["fair_pinnacle"] == round(1 / x["prob"], 2)
    assert x["ev_by_best"] == x["ev"] and x["ev"] > 0.01

    # только Fonbet: Пари/Марафон — прочерк, EV считается по Fonbet
    db2 = sqlite3.connect(str(tmp_path / "b.db"))
    db2.row_factory = sqlite3.Row
    v2 = _view()
    v2.ru_odds = {"fonbet": {"pteam": {"1": {"team1": {"0.5": {"over": 1.8}}}}}}
    em.collect(v2, "hockey", P(), "evF", db=db2)
    x2 = em.for_match(db2, "H", "A")["legs"][0]
    assert x2["pari"] is None and x2["marathon"] is None
    assert x2["fonbet"] == 1.8 and x2["best_book"] == "fonbet" and x2["ev"] > 0
