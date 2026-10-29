import pytest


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
