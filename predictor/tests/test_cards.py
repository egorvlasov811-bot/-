from footy import cards
from footy.ru_names import ru


def test_bet_names():
    assert cards.bet_name("ТБ 2.5") == "ТБ (2.5)"
    assert cards.bet_name("ТМ 9.5 угл.") == "Угловые ТМ (9.5)"
    assert cards.bet_name("ТБ 3.5 карт.") == "Ж/К ТБ (3.5)"
    assert cards.bet_name("П1 (Arsenal FC)") == "П1"
    assert cards.bet_name("П2 Lens") == "П2"
    assert cards.bet_name("Ничья") == "X"
    assert cards.bet_name("ИТБ 0.5 Lens", "away") == "ИТБ2 (0.5)"
    assert cards.bet_name("Обе забьют — да") == "Обе забьют: да"
    assert cards.bet_name("1X") == "1X"


def test_header_like_tip_channels():
    d = {"home": "Le Havre AC", "away": "AJ Auxerre", "kickoff": "2026-10-18T14:15:00Z",
         "competition_name": "Франция — Лига 1"}
    assert cards.header(d) == ["⚽ Франция. Лига 1", "18 октября 2026 (17:15)", "Гавр - Осер"]
    assert cards._price(1.949) == "1.949" and cards._price(1.6) == "1.6"
    assert ru("Unknown United FC") == "Ункновн Унитед"
