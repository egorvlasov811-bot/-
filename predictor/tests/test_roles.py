import json
from types import SimpleNamespace

import pytest

from footy import roles

CFG = {
    "meta": {"golden_min_hit": 0.78, "golden_min_n": 50, "anti_max_hit": 0.25, "anti_min_n": 40},
    "nba": {"Team A": {"home_fav": {"hit": 0.82, "n": 104, "src": "test"}},
            "Team B": {"away_dog": {"hit": 0.13, "n": 69, "src": "test"}}},
    "nhl": {"Team C": {"home_dog": {"hit": 0.91, "n": 0, "src": "user-journal"}}},
}


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "roles.json"
    p.write_text(json.dumps(CFG), encoding="utf-8")
    monkeypatch.setenv("FOOTY_ROLES", str(p))
    roles.reset_cache()
    yield
    roles.reset_cache()


def test_role_mark_classes(cfg):
    assert roles.role_mark("nba", "Team A", "home", "fav")["cls"] == "golden"
    assert roles.role_mark("nba", "Team B", "away", "dog")["cls"] == "anti"
    assert roles.role_mark("nba", "Team A", "away", "fav") is None
    assert roles.role_mark("nba", "Unknown", "home", "fav") is None
    # ручная метка без n (журнал пользователя) тоже работает
    assert roles.role_mark("nhl", "Team C", "home", "dog")["cls"] == "golden"


def test_slot_of():
    assert roles.slot_of("H", "A", "H", 0.6) == ("home", "fav")
    assert roles.slot_of("H", "A", "A", 0.6) == ("away", "fav")
    assert roles.slot_of("H", "A", "A", 0.4) == ("away", "dog")


def test_adjust_prob_direction(cfg):
    p2, mark = roles.adjust_prob(0.70, "nba", "Team A", "X", "Team A")
    assert mark["cls"] == "golden" and p2 > 0.70
    p3, mark = roles.adjust_prob(0.35, "nba", "X", "Team B", "Team B")
    assert mark["cls"] == "anti" and p3 < 0.35
    # обученный k имеет приоритет над статикой: k<1 режет даже золотую роль
    learned = {("nba", "Team A", "home", "fav"): {"n": 20, "won": 10, "exp": 14.0,
                                                  "k": (10 + 15) / (14 + 15)}}
    p4, _ = roles.adjust_prob(0.70, "nba", "Team A", "X", "Team A", learned)
    assert p4 == pytest.approx(0.70 * 25 / 29)   # k = (10+15)/(14+15), без кэпа
    # нет ни метки, ни обучения — шанс не трогаем
    p5, mark = roles.adjust_prob(0.60, "nba", "H", "A", "H")
    assert p5 == 0.60 and mark is None


def test_apply_to_view_drops_anti_marks_golden(cfg):
    anti_bet = SimpleNamespace(key=("ml", "away"), prob=0.35)
    golden_bet = SimpleNamespace(key=("ml", "home"), prob=0.70)
    plain_bet = SimpleNamespace(key=("totals", "over", "220.5"), prob=0.55)
    v = SimpleNamespace(picks=[(anti_bet, "средняя"), (golden_bet, "низкая"),
                               (plain_bet, "низкая")],
                        warnings=[])
    roles.apply_to_view(v, "nba", "Team A", "Team B")
    assert [b for b, _ in v.picks] == [golden_bet, plain_bet]   # анти-роль снята
    assert any("анти-роль" in w for w in v.warnings)
    assert any("золотая роль" in w for w in v.warnings)
