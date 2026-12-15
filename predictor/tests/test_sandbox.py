import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import pytest

from footy import miniapp, picks, sandbox as sb
from footy.data.rubk import RuEvent

NOW = datetime.now(timezone.utc).replace(microsecond=0)
KO = NOW + timedelta(hours=5)


class RB:
    def __init__(self):
        self.fb = [
            RuEvent("Арсенал", "Челси", KO, "Англия. Премьер-Лига. Сезон 26/27", {
                "1x2": {"home": 2.0, "draw": 3.5, "away": 3.8}, "dc": {"1X": 1.3, "12": 1.3, "X2": 1.8},
                "totals": {"2.5": {"over": 1.9, "under": 1.9}, "3": {"over": 2.4, "under": 1.55}},
                "btts": {"yes": 1.8, "no": 2.0}, "team1": {"1.5": {"over": 2.1, "under": 1.7}},
                "cards": {"3.5": {"over": 1.8, "under": 1.9}, "4": {"over": 2.5, "under": 1.5}}}),
            RuEvent("Бавария", "Байер", KO, "Германия. Бундеслига. Сезон 26/27",
                    {"1x2": {"home": 1.5, "draw": 4.5, "away": 6.0}}),
            RuEvent("Бавария II", "Аален", KO, "Германия. Бундеслига 3",
                    {"1x2": {"home": 1.5, "draw": 4.5, "away": 6.0}}),
        ]
        self.us = {"hockey": [RuEvent("Детройт", "Бостон", KO, "НХЛ. Регулярный чемпионат", {
            "ml": {"home": 2.1, "away": 1.75},
            "reg": {"1x2": {"home": 2.6, "draw": 4.2, "away": 2.2},
                    "totals": {"5.5": {"over": 1.9, "under": 1.9}},
                    "spreads": {"home": {"1.5": 1.5}, "away": {"-1.5": 2.5}}}})], "basketball": []}

    def events(self, book):
        return self.fb

    def us_events(self, book, sport):
        return self.us[sport]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_SANDBOX_IDS", "111")
    db = sb.connect(str(tmp_path / "s.db"))
    cat = sb.Catalog(RB(), clock=lambda: 0)
    return db, cat


def _ev(cat, home):
    return next(e for e in cat.events(NOW).values() if e["home"] == home)


def test_catalog_filters_our_leagues(env):
    _, cat = env
    evs = cat.events(NOW)
    assert {e["home"] for e in evs.values()} == {"Арсенал", "Бавария", "Детройт"}
    ars = _ev(cat, "Арсенал")
    keys = {x["key"]: x for m in sb.markets(ars) for x in m["outcomes"]}
    assert keys["1x2.home"]["bet"] == "П1" and keys["team1.1.5.over"]["bet"] == "ИТБ1 1.5"
    assert "cards.3.5.over" in keys and "cards.4.over" not in keys   # карточки — только x.5
    det = _ev(cat, "Детройт")
    keys = {x["key"]: x["bet"] for m in sb.markets(det) for x in m["outcomes"]}
    assert keys["ml.home"] == "Победа Детройт (с ОТ)"
    assert keys["reg.spreads.away.-1.5"] == "Фора Бостон -1.5 (осн. время)"
    assert sb.main_odds(det) == [2.6, 4.2, 2.2]


def test_place_validates_and_debits(env):
    db, cat = env
    ars, bay = _ev(cat, "Арсенал"), _ev(cat, "Бавария")
    with pytest.raises(sb.BetError, match="одного матча"):
        sb.place(db, cat, 111, [{"id": ars["id"], "key": "1x2.home"},
                                {"id": ars["id"], "key": "btts.yes"}], 100, now=NOW)
    with pytest.raises(sb.BetError) as e:      # видел 2.10, сейчас 2.0 — спросим
        sb.place(db, cat, 111, [{"id": ars["id"], "key": "1x2.home", "price": 2.1}], 100, now=NOW)
    assert e.value.changed == {f"{ars['id']}|1x2.home": 2.0}
    with pytest.raises(sb.BetError, match="меньше ставки"):
        sb.place(db, cat, 111, [{"id": ars["id"], "key": "1x2.home"}], 20000, now=NOW)
    r = sb.place(db, cat, 111, [{"id": ars["id"], "key": "1x2.home"},
                                {"id": bay["id"], "key": "1x2.home"}], 1000, now=NOW)
    assert r["price"] == 3.0 and r["balance"] == sb.START - 1000
    with pytest.raises(sb.BetError, match="начался"):
        sb.place(db, cat, 111, [{"id": ars["id"], "key": "1x2.home"}], 100, now=KO)


class Res:
    def football_any(self, day):
        return [{"id": 1, "home": "Arsenal", "away": "Chelsea", "hg": 2, "ag": 1,
                 "utc": KO.isoformat(), "status": "FT"},
                {"id": 2, "home": "Bayern München", "away": "Bayer Leverkusen", "hg": 1, "ag": 1,
                 "utc": KO.isoformat(), "status": "FT"}]

    def football_stats(self, fid):
        return {"yc": 3, "rc": 0, "corners": 9}

    def us_day(self, sport, day):
        return [{"home": "Detroit Red Wings", "away": "Boston Bruins", "hg": 3, "ag": 2,
                 "ot": True, "final": True, "utc": KO.isoformat()}]


def test_settle_pays_and_reports(env):
    db, cat = env
    ars, bay, det = _ev(cat, "Арсенал"), _ev(cat, "Бавария"), _ev(cat, "Детройт")
    sb.place(db, cat, 111, [{"id": ars["id"], "key": "1x2.home"}], 100, now=NOW)        # 200
    sb.place(db, cat, 111, [{"id": ars["id"], "key": "cards.3.5.under"}], 100, now=NOW)  # 190
    sb.place(db, cat, 111, [{"id": ars["id"], "key": "1x2.home"},
                            {"id": bay["id"], "key": "1x2.home"}], 100, now=NOW)        # 0
    sb.place(db, cat, 111, [{"id": det["id"], "key": "ml.home"}], 100, now=NOW)          # 210
    sb.place(db, cat, 111, [{"id": det["id"], "key": "reg.1x2.draw"}], 100, now=NOW)     # 420
    assert sb.settle(db, Res(), NOW) == []                                               # рано
    closed = sb.settle(db, Res(), KO + timedelta(hours=3))
    assert sorted(b["status"] for b in closed) == ["lost", "won", "won", "won", "won"]
    acc = sb.account(db, 111)
    assert acc["balance"] == pytest.approx(sb.START - 500 + 200 + 190 + 210 + 420)
    st = sb.stats(db, 111)
    assert st["settled"] == 5 and st["won"] == 4
    assert [p["uid"] for p in sb.leaders(db)][0] == 111
    # песочница не попадает в отчёт по реальным ставкам
    assert picks.report(db)["coupons"]["n"] == 0


def test_autobet_mirrors_bot_value_pick(env):
    db, cat = env
    picks.add_pick(db, source="footy", home="Arsenal", away="Chelsea", kickoff=KO.isoformat(),
                   bet="ТБ 2.5", status="VALUE", price=1.9)
    assert sb.autobet(db, cat, NOW) == 1
    assert sb.autobet(db, cat, NOW) == 0
    b = sb.bets(db, sb.CLAUDE)[0]
    assert b["legs"][0]["bet"] == "ТБ 2.5" and b["stake"] == sb.AUTOBET_STAKE


def _init_data(token, user, auth_date):
    pairs = {"auth_date": str(auth_date), "query_id": "AAE", "user": json.dumps(user)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def test_init_data_signature():
    tok = "123:abc"
    now = time.time()
    good = _init_data(tok, {"id": 111, "first_name": "Егор"}, int(now))
    assert miniapp.check_init_data(good, tok, now)["id"] == 111
    assert miniapp.check_init_data(good, "123:other", now) is None
    assert miniapp.check_init_data(good.replace("111", "222"), tok, now) is None
    old = _init_data(tok, {"id": 111}, int(now) - 2 * 86400)
    assert miniapp.check_init_data(old, tok, now) is None


def test_app_routes(env):
    db, cat = env
    app = miniapp.App("t", catalog=cat)
    app._local.db = db
    me = app.route("GET", "/api/me", {}, {}, {"id": 111, "first_name": "Егор"})
    assert me["balance"] == sb.START and me["owner"]
    evs = app.route("GET", "/api/events", {"sport": "hockey"}, {}, {"id": 111})
    assert len(evs) == 1 and evs[0]["main"][1] == 4.2


def test_lab_bets_each_market_line_once_and_reports(env, monkeypatch):
    monkeypatch.setenv("FOOTY_LAB", "1")
    db, cat = env
    import footy.service as svc
    rows = [{"group": "goals", "label": "ТБ 2.5", "prob": 0.55, "side": None},
            {"group": "goals", "label": "ТМ 2.5", "prob": 0.45, "side": None},
            {"group": "goals", "label": "ТБ 3", "prob": 0.30, "side": None},       # шанс мал
            {"group": "cards", "label": "ТМ 3.5 карт.", "prob": 0.52, "side": None},
            {"group": "cards", "label": "ТБ 4 карт.", "prob": 0.40, "side": None},  # не x.5 — нет у Пари
            {"group": "1x2", "label": "П1 (Arsenal)", "prob": 0.5, "side": "home"}]
    monkeypatch.setattr(svc, "market_rows", lambda d: rows)
    d = {"home": "Arsenal", "away": "Chelsea", "kickoff": KO.isoformat()}
    assert sb.lab_record(d, db, cat, NOW) == 3
    assert sb.lab_record(d, db, cat, NOW) == 0                    # не дублируем
    names = {b["uid"]: b["legs"][0]["bet"] for u in sb.LAB for b in sb.bets(db, u)}
    assert names == {-11: "ТБ 2.5", -12: "ТМ 2.5", -10: "Ж/К ТМ 3.5"}
    sb.settle(db, Res(), KO + timedelta(hours=3))                 # 2:1, жёлтых 3
    rep = sb.lab_report(db)
    assert "🧪 Тест: ТБ голов" in rep and "зашло 100%" in rep
    lead = sb.leaders(db)
    assert [p["lab"] for p in lead][-1] is True                   # лаборатория — в конце


def test_nhl_lab_maps_reg_markets_to_pari(env, monkeypatch):
    monkeypatch.setenv("FOOTY_LAB", "1")
    db, cat = env
    from types import SimpleNamespace as NS
    from footy.hockey_service import HBet
    g = NS(home="Detroit Red Wings", away="Boston Bruins", start=KO.isoformat())
    bets = [HBet("Победа Detroit Red Wings (с ОТ)", 0.47, None, None, None, ("ml", "home")),
            HBet("Ничья (осн. время)", 0.22, None, None, None, ("reg1x2", "draw")),        # мал шанс
            HBet("ТБ 5.5 (осн. время)", 0.48, None, None, None, ("regtot", "over", "5.5")),
            HBet("Фора Boston Bruins -1.5 (осн. время)", 0.41, None, None, None,
                 ("regsp", "away", "-1.5")),
            HBet("ТБ 6.5 (осн. время)", 0.40, None, None, None, ("regtot", "over", "6.5"))]  # нет у Пари
    v = NS(game=g, bets=bets)
    assert sb.lab_record_us(v, db, cat, NOW) == 3
    assert sb.lab_record_us(v, db, cat, NOW) == 0
    got = {u: sb.bets(db, u)[0]["legs"][0]["bet"] for u in sb.LAB_NHL if sb.bets(db, u)}
    assert got == {-24: "Победа Детройт (с ОТ)", -20: "ТБ 5.5 (осн. время)",
                   -21: "Фора Бостон -1.5 (осн. время)"}


def test_advice_maps_archive_picks_to_line(env):
    db, cat = env
    sb._ADVICE["t"] = -1e18
    picks.add_pick(db, source="footy", home="Arsenal", away="Chelsea", kickoff=KO.isoformat(),
                   bet="ТБ (2.5)", prob=0.55, price=1.85, status="PLAY")
    picks.add_pick(db, source="footy", sport="hockey", home="Detroit Red Wings", away="Boston Bruins",
                   kickoff=KO.isoformat(), bet="Фора Boston Bruins -1.5 (осн. время)", prob=0.36,
                   price=2.5, status="LEAN")
    adv = sb.advice(db, cat, ttl=0, now=NOW)
    ars, det = _ev(cat, "Арсенал"), _ev(cat, "Детройт")
    a = adv[ars["id"]][0]
    assert a["key"] == "totals.2.5.over" and a["verdict"] == "✅ ставь" and a["ok"]
    h = adv[det["id"]][0]
    assert h["key"] == "reg.spreads.away.-1.5" and h["verdict"].startswith("⏳ ждём от") and not h["ok"]


class CountingRB(RB):
    def __init__(self):
        super().__init__()
        self.loads = 0

    def events(self, book):
        self.loads += 1
        return super().events(book)

    def us_events(self, book, sport):
        self.loads += 1
        return super().us_events(book, sport)


def test_catalog_snapshots_on_schedule_not_ttl():
    """Снимки: первый запрос, 20:00 МСК, за час до старта — не чаще."""
    from footy import sandbox as _sb
    ko = datetime(2026, 12, 15, 19, 0, tzinfo=timezone.utc)      # 22:00 МСК

    class FixedRB(CountingRB):
        def events(self, book):
            self.loads += 1
            return [RuEvent("Арсенал", "Челси", ko, "Англия. Премьер-Лига. Сезон 26/27",
                            {"1x2": {"home": 2.0, "draw": 3.5, "away": 3.8}})]

    rb = FixedRB()
    cat = _sb.Catalog(rb, clock=lambda: 0)
    SNAP = 3                                # один снимок = events + us_events×2

    def tick(t):
        before = rb.loads
        cat.events(t)
        return rb.loads - before

    noon = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)     # 15:00 МСК
    assert tick(noon) == SNAP                                     # первый снимок
    assert tick(noon + timedelta(minutes=1)) == 0                 # обычные запросы не дёргают
    assert tick(noon + timedelta(hours=2)) == 0
    evening = datetime(2026, 12, 15, 17, 5, tzinfo=timezone.utc)  # 20:05 МСК
    assert tick(evening) == SNAP                                  # вечерний снимок
    assert tick(evening + timedelta(minutes=30)) == 0             # второй за день не нужен
    pre = ko - timedelta(minutes=60)                              # за час до старта
    assert tick(pre) == SNAP
    assert tick(pre + timedelta(minutes=2)) == 0                  # свежее 5 мин — без повтора
