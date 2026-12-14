from types import SimpleNamespace

from footy import context


def _g(h, a, start, hg, ag):
    return SimpleNamespace(home=h, away=a, start=start, hg=hg, ag=ag)


GAMES = [
    _g("Alpha", "Beta", "2026-12-01T00:00:00Z", 3, 1),
    _g("Gamma", "Alpha", "2026-12-03T00:00:00Z", 0, 2),
    _g("Alpha", "Beta", "2026-12-06T00:00:00Z", 1, 1),
    _g("Alpha", "Beta", "2026-12-10T00:00:00Z", 2, 4),
    _g("Gamma", "Beta", "2026-12-11T00:00:00Z", 5, 0),
]


def test_rest_days_and_flags():
    assert context.rest_days(GAMES, "Alpha", "2026-12-14T00:00:00Z") == 4
    assert context.rest_days(GAMES, "Beta", "2026-12-14T00:00:00Z") == 3
    assert context.rest_days(GAMES, "Unknown", "2026-12-14T00:00:00Z") is None
    lines = context.game_context(GAMES, "Alpha", "Gamma", "2026-12-14T00:00:00Z")
    assert any("back-to-back" not in l for l in lines)
    tired = context.game_context(GAMES, "Alpha", "Gamma", "2026-12-04T00:00:00Z")
    assert any("back-to-back" in l for l in tired)      # Alpha играла 01.12 и 03.12


def test_h2h_perspective():
    h = context.h2h(GAMES, "Alpha", "Beta")
    assert h["n"] == 3 and (h["w"], h["d"], h["l"]) == (1, 1, 1)
    rev = context.h2h(GAMES, "Beta", "Alpha")            # от лица Beta та же тройка
    assert (rev["w"], rev["d"], rev["l"]) == (1, 1, 1)
    assert context.h2h(GAMES, "Alpha", "Delta") is None


def test_standing_rank_and_ot_point():
    st = context.standing(GAMES, "Alpha", "2026-12-14T00:00:00Z")
    assert st["pos"] == 1 and st["n"] == 3               # 5 очков из 8
    assert abs(st["pct"] - 0.625) < 1e-9
    ot = SimpleNamespace(home="A", away="B", start="2026-12-01T00:00:00Z",
                         hg=2, ag=3, last_period="OT")
    st2 = context.standing([ot], "A", "2026-12-14T00:00:00Z")
    assert st2["pct"] == 0.5                             # очко за ОТ-поражение


def test_game_context_lines():
    lines = context.game_context(GAMES, "Alpha", "Beta", "2026-12-14T00:00:00Z")
    assert any("отдых" in l for l in lines)
    assert any("очные" in l for l in lines)              # у пары Alpha–Beta 3 встречи
    assert any("таблица" in l for l in lines)
    none_ = context.game_context(GAMES, "Alpha", "Gamma", "2026-12-14T00:00:00Z")
    assert not any("очные" in l for l in none_)          # одна встреча — не показываем
