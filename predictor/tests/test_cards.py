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


def test_play_tier_within_pari_margin():
    from footy.cards import card_picks, match_card
    from tests.test_props import _d
    d = _d()
    # ТМ 3.5: шанс 75%, честно от 1.35; Пари 1.33 → −0.25% → 🟡 МОЖНО
    # ТБ 1.5: шанс 73%, Пари 1.30 → −5% → нет
    d["ru_odds"] = {"pari": {"totals": {"3.5": {"over": 3.6, "under": 1.33},
                                        "1.5": {"over": 1.30, "under": 3.3}}}}
    cp = card_picks(d)
    play = [p for p in cp["picks"] if p["status"] == "PLAY"]
    assert [p["bet"] for p in play] == ["ТМ (3.5)"]
    assert "🟡 <b>МОЖНО · ТМ (3.5) 1.33</b>" in match_card(d)
