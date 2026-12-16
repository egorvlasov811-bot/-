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
    monkeypatch.setattr(journal, "record", lambda *a, **k: calls.append("football") or 4)
    monkeypatch.setattr(journal, "update_results", lambda *a, **k: 0)
    monkeypatch.setattr("footy.hockey_service.HockeyService",
                        lambda: types.SimpleNamespace(odds_provider=None))
    monkeypatch.setattr("footy.basketball_service.BasketballService",
                        lambda: types.SimpleNamespace(odds_provider=None))
    path = str(tmp_path / "s.db")
    rc = cli.main(["snapshot-all", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and calls == ["nhl", "nba", "football"]
    assert "снимки: nhl=2, nba=3, football=4" in out and "МСК" in out
    calls.clear()
    rc = cli.main(["snapshot-all", "--sport", "nhl", "--db", path])
    assert rc == 0 and calls == ["nhl"]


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
