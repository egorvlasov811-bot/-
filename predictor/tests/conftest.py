import socket

import pytest


@pytest.fixture(autouse=True)
def _no_odds_api(monkeypatch):
    """Тесты не ходят в The Odds API: кредиты не тратятся. Провайдеры в тестах
    создаются с фейковым fetch; любой реальный запрос к домену блокируется."""
    real_connect = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if "the-odds-api" in str(host):
            raise OSError("тесты не ходят в The Odds API (кредиты): используй фейковый fetch")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture(autouse=True)
def _no_ru_books(monkeypatch):
    """Тесты не ходят в Пари/Фонбет: линии российских контор выключены."""
    monkeypatch.setenv("FOOTY_RU_BOOKS", "")
    monkeypatch.setenv("FOOTY_MONEYPUCK", "")
    monkeypatch.setenv("FOOTY_PAPER", "")
    monkeypatch.setenv("FOOTY_REVIEW_BLOCK", "")
    monkeypatch.setenv("FOOTY_ESPN_LINEUPS", "")
    monkeypatch.setenv("FOOTY_LAB", "")
    monkeypatch.setenv("FOOTY_MOTIVATION", "")
    monkeypatch.setenv("FOOTY_BANK", "")
    monkeypatch.setenv("FOOTY_JOURNAL_AUTO", "")
    monkeypatch.setenv("FOOTY_HIST_ADJ", "")
    monkeypatch.setenv("FOOTY_LEAGUE_PARAMS", "")
