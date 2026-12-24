"""Спека 24.12: ротация ключей The Odds API — пул через запятую, проактивный
выбор первого рабочего (проба /sports), сессионный кэш рабочего ключа,
честная ошибка со списком остатков когда все ключи на нуле; одиночный ключ
работает; кэш не мешает смене пула (перезапуск). Сеть мокается (fetch)."""
import pytest

from footy.data import oddsapi
from footy.data.http import HttpClient
from footy.data.oddsapi import OddsApiProvider


def _provider(keys, fake):
    return OddsApiProvider(api_key=keys, http=HttpClient(fetch=fake, cache_dir=None))


def _fetch_by_key(status_by_key, calls=None):
    def fetch(url, headers, params, timeout):
        k = params.get("apiKey")
        if calls is not None:
            calls[k] = calls.get(k, 0) + 1
        st = status_by_key.get(k, 200)
        if st == 200:
            return 200, {"ok": True, "key": k}, None
        return st, None, None
    return fetch


def test_401_first_key_falls_to_second(tmp_path, monkeypatch):
    monkeypatch.setattr(oddsapi, "_SESSION_WORKING_KEY", None)
    p = _provider("k1,k2", _fetch_by_key({"k1": 401, "k2": 200}))
    out = p._get(oddsapi.BASE_URL + "/sports/icehockey_nhl/odds", {})
    assert out["key"] == "k2"
    assert p.api_key == "k2"


def test_single_key_without_comma_works(monkeypatch):
    monkeypatch.setattr(oddsapi, "_SESSION_WORKING_KEY", None)
    p = _provider("solo", _fetch_by_key({"solo": 200}))
    assert p._get(oddsapi.BASE_URL + "/sports", {})["key"] == "solo"
    assert p.api_key == "solo"


def test_all_zero_raises_honest_error_with_remaining(monkeypatch):
    monkeypatch.setattr(oddsapi, "_SESSION_WORKING_KEY", None)
    p = _provider("k1,k2", _fetch_by_key({"k1": 401, "k2": 401}))
    monkeypatch.setattr(p, "remaining_by_key", lambda: [0, 0])
    with pytest.raises(RuntimeError, match="Остатки кредитов"):
        p._get(oddsapi.BASE_URL + "/sports", {})


def test_session_cache_skips_dead_key_on_new_provider(monkeypatch):
    monkeypatch.setattr(oddsapi, "_SESSION_WORKING_KEY", "k2")
    calls = {}
    p = _provider("k1,k2", _fetch_by_key({"k1": 401, "k2": 200}, calls))
    p._get(oddsapi.BASE_URL + "/sports", {})
    assert calls.get("k1", 0) == 0      # мёртвый ключ не пробовали again
    assert p.api_key == "k2"


def test_probe_skips_zero_remaining_even_if_200(monkeypatch):
    """/sports отдаёт 200 и при нуле кредитов — рабочий только remaining>0."""
    monkeypatch.setattr(oddsapi, "_SESSION_WORKING_KEY", None)

    class R:
        def __init__(self, rem):
            self.status_code = 200
            self.headers = {"x-requests-remaining": str(rem)}

    def fake_get(url, params=None, timeout=None):
        return R(0 if params["apiKey"] == "k1" else 500)
    monkeypatch.setattr("requests.get", fake_get)
    p = _provider("k1,k2", _fetch_by_key({"k1": 200, "k2": 200}))
    assert p._get_working_key() == 1          # k1 (200, но 0) пропущен
    assert oddsapi._SESSION_WORKING_KEY == "k2"
    assert p._get(oddsapi.BASE_URL + "/sports", {})["key"] == "k2"


def test_construction_does_not_probe_network(monkeypatch):
    monkeypatch.setattr(oddsapi, "_SESSION_WORKING_KEY", None)

    def boom(url, headers, params, timeout):
        raise AssertionError("сеть на конструкторе недопустима")
    p = _provider("k1,k2", boom)        # lazy: проба только при первом _get
    assert p.keys == ["k1", "k2"]
