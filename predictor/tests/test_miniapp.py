"""Локальный dev-режим miniapp: пуск без Telegram-initData только с 127.0.0.1
и только при FOOTY_SANDBOX_DEV=1."""
import json
import threading
from datetime import timedelta
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

import pytest

from footy import miniapp, sandbox as sb
from footy.data.rubk import RuEvent

from test_sandbox import KO, NOW


class RB:
    def __init__(self):
        self.fb = [RuEvent("Арсенал", "Челси", KO, "Англия. Премьер-Лига. Сезон 26/27",
                           {"1x2": {"home": 2.0, "draw": 3.5, "away": 3.8}})]

    def events(self, book):
        return self.fb

    def us_events(self, book, sport):
        return []


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_SANDBOX_IDS", "111")
    db_path = str(tmp_path / "m.db")
    cat = sb.Catalog(RB(), clock=lambda: 0)
    app = miniapp.App("t", db_path=db_path, catalog=cat)

    def run(dev: bool):
        if dev:
            monkeypatch.setenv("FOOTY_SANDBOX_DEV", "1")
        else:
            monkeypatch.delenv("FOOTY_SANDBOX_DEV", raising=False)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), miniapp.make_handler(app))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"

    yield run
    sb.connect(db_path).close()


def _get(base, path):
    try:
        with urlopen(base + path, timeout=5) as r:
            return r.status, json.loads(r.read())
    except Exception as e:                       # urllib кладёт HTTPError
        return e.code, json.loads(e.read())


def _post(base, path, body):
    req = Request(base + path, data=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except Exception as e:
        return e.code, json.loads(e.read())


def test_dev_mode_allows_localhost_without_initdata(server):
    httpd, base = server(dev=True)
    try:
        st, me = _get(base, "/api/me")
        assert st == 200 and me["uid"] == 111 and me["owner"]
        st, evs = _get(base, "/api/events")
        assert st == 200 and evs and evs[0]["home"] == "Арсенал"
    finally:
        httpd.shutdown()


def test_dev_mode_off_requires_telegram_auth(server):
    httpd, base = server(dev=False)
    try:
        st, body = _get(base, "/api/me")
        assert st == 401 and "боте" in body["error"]
    finally:
        httpd.shutdown()


def test_dev_mode_places_bet(server):
    httpd, base = server(dev=True)
    try:
        _, evs = _get(base, "/api/events")
        ev = evs[0]
        st, res = _post(base, "/api/bet",
                        {"legs": [{"id": ev["id"], "key": "1x2.home"}], "stake": 100})
        assert st == 200 and res["price"] == 2.0 and res["balance"] == sb.START - 100
        _, me = _get(base, "/api/me")
        assert me["stats"]["open"] == 1
    finally:
        httpd.shutdown()
