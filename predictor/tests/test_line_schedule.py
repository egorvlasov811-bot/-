"""Расписание снимков: CLI snapshot-all, кэш покрывает окно 15 ч,
веб/дашборд не дёргают The Odds API (кредиты только по клику/агенту)."""
import json
import types
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

from footy import cli
from footy.data.http import HttpClient
from footy.data.oddsapi import OddsApiProvider


def test_snapshot_all_cli_wiring(tmp_path, monkeypatch, capsys):
    from footy import hockey_journal as hj, basketball_journal as bj, journal
    calls = []
    monkeypatch.setattr(hj, "snapshot_all", lambda svc, db, hours=30: calls.append("nhl") or 2)
    monkeypatch.setattr(bj, "snapshot_all", lambda svc, db, hours=30: calls.append("nba") or 3)
    monkeypatch.setattr(hj, "snapshot_khl", lambda provider, db, hours=36: calls.append("khl") or 0)
    monkeypatch.setattr(journal, "record", lambda *a, **k: calls.append("football") or 4)
    monkeypatch.setattr(journal, "update_results", lambda *a, **k: 0)
    monkeypatch.setattr("footy.hockey_service.HockeyService",
                        lambda: types.SimpleNamespace(odds_provider=None))
    monkeypatch.setattr("footy.basketball_service.BasketballService",
                        lambda: types.SimpleNamespace(odds_provider=None))
    path = str(tmp_path / "s.db")
    rc = cli.main(["snapshot-all", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and calls == ["nhl", "nba", "khl", "football"]
    assert "снимки: nhl=2, nba=3, khl=0, football=4" in out and "МСК" in out
    calls.clear()
    rc = cli.main(["snapshot-all", "--sport", "nhl", "--db", path])
    assert rc == 0 and calls == ["nhl"]


def test_journal_light_flag_wiring(tmp_path, monkeypatch, capsys):
    """--light прокидывается в сервис, --window 12 — в snapshot_all;
    без --light поведение прежнее (полный разбор, окно 30 ч)."""
    from footy import hockey_journal as hj, basketball_journal as bj
    seen = {}

    class Svc:
        light = False
        odds_provider = None
        data = None

    monkeypatch.setattr("footy.hockey_service.HockeyService", Svc)
    monkeypatch.setattr("footy.basketball_service.BasketballService", Svc)
    monkeypatch.setattr(hj, "snapshot_all",
                        lambda svc, db, hours=30: seen.update(nhl=(svc.light, hours)) or 1)
    monkeypatch.setattr(bj, "snapshot_all",
                        lambda svc, db, hours=30: seen.update(nba=(svc.light, hours)) or 1)
    monkeypatch.setattr(hj, "update_results", lambda db, data: 0)
    monkeypatch.setattr(bj, "update_results", lambda db, data: 0)
    path = str(tmp_path / "light.db")
    rc = cli.main(["nhl-journal", "run", "--snapshot", "--light", "--window", "12",
                   "--db", path])
    assert rc == 0 and seen["nhl"] == (True, 12.0)
    rc = cli.main(["nba-journal", "run", "--snapshot", "--light", "--window", "12",
                   "--db", path])
    assert rc == 0 and seen["nba"] == (True, 12.0)
    rc = cli.main(["nhl-journal", "run", "--snapshot", "--db", path])
    assert rc == 0 and seen["nhl"] == (False, 30.0)


def test_light_snapshot_skips_period_and_extra_markets(tmp_path, monkeypatch):
    """light=True: без периодных ТБ/ИТБ и без per-event запросов доп. рынков;
    light=False — оба хука работают как раньше."""
    from footy import extra_markets
    from footy.data.goalies import GoalieSource
    from footy.data.nhl import NhlGame
    from footy.data.oddsapi import EventOdds
    from footy.hockey_service import HockeyService

    calls = []
    monkeypatch.setattr(extra_markets, "collect", lambda *a, **k: calls.append("extra"))
    monkeypatch.setattr(HockeyService, "_period_bets",
                        lambda self, v: calls.append("period"))

    class FakeData:
        def day(self, d):
            return []

    class FakeModel:
        def probs(self, home, away):
            return {"ml_home": 0.60, "ml_away": 0.40, "lam_home": 3.3, "lam_away": 2.7}

    class FakeOdds:
        def events(self, sport, markets=""):
            assert markets == "h2h,totals,spreads"   # только основные рынки
            return [EventOdds("H", "A", "2026-10-17T23:00:00Z",
                              odds={"ml": {"home": 1.80, "away": 2.30}},
                              fair={"ml": {"home": 1.75, "away": 2.25}})]

    g = NhlGame(7, "2026-10-17", "2026-10-17T23:00:00Z", "H", "A", "HOM", "AWY", "FUT")

    def svc():
        s = HockeyService(FakeOdds(), data=FakeData(),
                          goalies=GoalieSource(directory=str(tmp_path),
                                               get=lambda url: "<html></html>"))
        s._model = FakeModel()
        s._model_day = datetime.now(timezone.utc).date().isoformat()
        return s

    s = svc()
    s.analyze(g)
    assert "extra" in calls and "period" in calls
    calls.clear()
    s = svc()
    s.light = True
    v = s.analyze(g)
    assert calls == [] and not getattr(v, "extra", None)
    assert any(b.key[0] == "ml" for b in v.bets)   # основные рынки на месте


def test_light_basketball_skips_team_totals_and_extra(tmp_path, monkeypatch):
    from footy import basketball as bb, extra_markets
    from footy.basketball_service import BasketballService
    from footy.data.nba import NbaGame
    from footy.data.oddsapi import EventOdds

    calls = []
    monkeypatch.setattr(extra_markets, "collect", lambda *a, **k: calls.append("extra"))
    monkeypatch.setattr(BasketballService, "_team_total_bets",
                        lambda self, v, model, g: calls.append("itb"))

    g = NbaGame(9, "2026-10-21", "2026-10-21T23:00:00Z", "Home Team", "Away Team",
                "HOM", "AWY", "pre")

    class Odds:
        def events(self, sport, markets=""):
            assert markets == "h2h,spreads,totals"
            return [EventOdds("Home Team", "Away Team", g.start,
                              odds={"ml": {"home": 1.95, "away": 2.0}},
                              fair={"ml": {"home": 1.87, "away": 2.07}})]

    class M:
        sigma, sigma_t = 12.0, 18.0
        def predict(self, h, a, bh=False, ba=False):
            return {"pts_home": 112, "pts_away": 110, "margin": 2.0, "total": 222,
                    "p_home": bb._phi(2 / 12), "sigma": 12.0, "sigma_t": 18.0}
        p_cover = bb.NbaModel.p_cover
        p_over = bb.NbaModel.p_over

    def svc():
        s = BasketballService(Odds(), get=lambda url: {})
        s._model, s._av = M(), bb.Availability()
        s._day = datetime.now(timezone.utc).date().isoformat()
        return s

    s = svc()
    s.analyze(g)
    assert "extra" in calls and "itb" in calls
    calls.clear()
    s = svc()
    s.light = True
    v = s.analyze(g)
    assert calls == [] and not getattr(v, "extra", None)
    assert any(b.key[0] == "ml" for b in v.bets)


def test_web_render_never_calls_odds_api(tmp_path, monkeypatch):
    """Старт сервиса и отрисовка дашборда — без запросов к The Odds API."""
    from footy import web
    from footy.service import FootyService

    def _boom(self, url, params):
        raise AssertionError("implicit-запрос к The Odds API на пути веба!")

    monkeypatch.setattr(OddsApiProvider, "_get", _boom)
    monkeypatch.setenv("ODDS_API_KEY", "k")
    svc = FootyService()                      # старт: никаких запросов
    assert svc.competitions()                 # каталог из локальной истории
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(svc))
    import threading
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/dashboard", timeout=5) as r:
            assert r.status == 200 and "дашборд" in r.read().decode()
        with urllib.request.urlopen(base + f"/api/dashboard?db={tmp_path / 'd.db'}",
                                    timeout=10) as r:
            d = json.load(r)
        assert "selections" in d and "clv" in d
    finally:
        httpd.shutdown()
        httpd.server_close()


def _event():
    start = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
    return [{"id": "e1", "home_team": "H", "away_team": "A", "commence_time": start,
             "bookmakers": [{"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
                 {"name": "H", "price": 1.9}, {"name": "A", "price": 2.0}]}]}]}]


def test_cache_covers_window_and_zero_bypasses(tmp_path, monkeypatch):
    """TTL=54000 (15 ч): повторный прогон в окне не тратит кредиты;
    TTL=0 (плановый агент/ручной клик) — всегда свежий запрос."""
    n = {"fetch": 0}

    def fake_fetch(url, headers, params, timeout):
        n["fetch"] += 1
        return 200, _event(), None

    client = HttpClient(fetch=fake_fetch, cache_dir=str(tmp_path / "cache"))
    client.ttl = 54000
    op = OddsApiProvider(api_key="k", http=client)
    op.events("icehockey_nhl")
    op.events("icehockey_nhl")               # второй прогон в окне — из кэша
    assert n["fetch"] == 1
    client.ttl = 0                           # агент line-snapshot / refresh-line
    op.events("icehockey_nhl")
    assert n["fetch"] == 2
