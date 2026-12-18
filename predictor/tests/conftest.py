import socket

import pytest


@pytest.fixture(autouse=True)
def _no_external_network(monkeypatch):
    """Тесты офлайн: ни The Odds API (кредиты), ни бесплатных ESPN/NHL/
    football-data/FPL. Провайдеры в тестах — с фейковым fetch; любой реальный
    внешний запрос блокируется. Локальные тест-серверы (localhost) разрешены."""
    real_connect = socket.socket.connect

    def connect(self, address):
        host = str(address[0] if isinstance(address, tuple) else address)
        if host in ("127.0.0.1", "::1", "localhost"):
            return real_connect(self, address)
        raise OSError(f"тесты не ходят в сеть ({host}): The Odds API тратит кредиты, "
                      "остальные API флапают офлайн — используй фейковый fetch/monkeypatch")

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture(autouse=True)
def _isolated_default_db(tmp_path, monkeypatch):
    """Вызовы без db (stake.recommend/vbank/дашборд без пути) не читают рабочую
    footy.db: иначе калибровочные сдвиги live-БД (и их кэш на 5 мин) делают
    тесты зависимыми от состояния прода — падают после каждого накопления
    результатов. Тесты со своей БД патчат DEFAULT_DB/shifts_cached сами."""
    from footy import journal, model_audit as ma
    monkeypatch.setattr(journal, "DEFAULT_DB", str(tmp_path / "default.db"))
    monkeypatch.setattr(ma, "_SHIFTS_CACHE", {"ts": 0.0, "shifts": {}})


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
    monkeypatch.setenv("FOOTY_HOCKEY_FACTORS", "0")   # star_out/goalie/b2b — в спец.тестах
    monkeypatch.setenv("FOOTY_ADAPTIVE_CALIBRATION", "0")   # калибровка — в спец.тестах
