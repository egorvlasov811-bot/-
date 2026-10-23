from footy import combos, poisson
from footy.picks import settle_football


def _d(lh=2.3, la=0.9):
    m = poisson.score_matrix(lh, la, 10)
    n = len(m)
    ph = sum(m[i][j] for i in range(n) for j in range(n) if i > j)
    pd = sum(m[i][i] for i in range(n))
    over = sum(m[i][j] for i in range(n) for j in range(n) if i + j > 2)
    btts = sum(m[i][j] for i in range(1, n) for j in range(1, n))
    return {"home": "Bayern Munich", "away": "SC Freiburg", "lambda": {"home": lh, "away": la},
            "1x2": {"home": ph, "draw": pd, "away": 1 - ph - pd},
            "totals": {"2.5": {"over": over}}, "btts": {"yes": btts}}


def test_suggest_favourite_combos():
    d = _d()
    cs = combos.suggest(d)
    assert cs and all(0.55 <= c["prob"] <= 0.80 for c in cs)
    assert len({c["bet"].split(" и ")[0] for c in cs}) == len(cs)
    # фаворит: «П1 и ТБ 1.5» должен быть среди вариантов и ниже шанса П1
    p1 = next(c for c in combos.candidates(d) if c["bet"] == "П1 и ТБ 1.5")
    assert p1["prob"] < d["1x2"]["home"]
    assert p1["need"] > 1 / p1["prob"]


def test_combo_codes_settle():
    assert settle_football("П1 и ТБ 2.5", "Bayern", "Freiburg", {"hg": 3, "ag": 1}) == 1.0
    assert settle_football("1X и обе забьют", "Bayern", "Freiburg", {"hg": 1, "ag": 1}) == 1.0
    assert settle_football("X2 и ТБ 1.5", "Bayern", "Freiburg", {"hg": 2, "ag": 0}) == 0.0
    assert settle_football("12 и ТБ 2.5", "Bayern", "Freiburg", {"hg": 2, "ag": 1}) == 1.0


def test_no_combos_without_lambda():
    assert combos.suggest({"home": "A", "away": "B"}) == []


def test_hockey_combo_settle():
    from footy.picks import settle_us
    assert settle_us("Детройт не проиграет и ТБ 5.5", "Ванкувер", "Детройт", 2, 5) == 1.0
    assert settle_us("Нью-Джерси не проиграет и ТБ 6.5", "Нью-Джерси", "Анахайм", 4, 1) == 0.0
    assert settle_us("Анахайм не проиграет", "Нью-Джерси", "Анахайм", 3, 2) is None


def test_marathon_combo_prices_and_value():
    d = _d()
    d["ru_odds"] = {"marathon": {"combos": {"П1 и ТБ 1.5": 9.0, "П1 и ТМ 3.5": 1.2}}}
    cs = {c["bet"]: c for c in combos.candidates(d)}
    assert cs["П1 и ТБ 1.5"]["price"] == 9.0 and cs["П1 и ТБ 1.5"]["book"] == "marathon"
    assert "П1 и ТМ 3.5" in cs                          # из линии конторы, не из шаблонов
    v = combos.value(d)
    assert [c["bet"] for c in v] == ["П1 и ТБ 1.5"]
    assert combos.suggest(d)[0]["bet"] == "П1 и ТБ 1.5"   # комбо с перевесом — первым
    assert "✅" in "\n".join(combos.lines(d, combos.suggest(d)))


def test_parse_marathon_combo_rows():
    from footy.data.rubk import parse_marathon_combos
    row = ('<tr data-mutable-id="x"><td class="text-align-left"data-mutable-id="-1_rowLabel"\n>\n'
           '<span>Байер 04 (победа) + тотал больше 2.5</span></td><td data-sel=\'{"epr":"2.06"}\'>'
           '<span data-selection-key="1@FirstTeamWinAndTotalOver1.yes">2.06</span></td></tr>'
           '<tr data-mutable-id="y"><td class="text-align-left"data-mutable-id="-2_rowLabel"\n>\n'
           '<span>Обе забьют + Байер 04 (победа)</span></td><td data-sel=\'{"epr":"2.52"}\'>'
           '<span data-selection-key="1@Both_Teams_To_Score___First_Team_To_Win.yes">2.52</span></td></tr>')
    assert parse_marathon_combos(row) == {"П1 и ТБ 2.5": 2.06, "П1 и обе забьют": 2.52}


def test_rotation_blocks_bets_on_rotated_side():
    from footy.cards import card_picks, favors
    from tests.test_props import _d as full
    d = full()
    d["1x2"] = {"home": 0.62, "draw": 0.22, "away": 0.16}
    d["double_chance"] = {"1X": 0.84, "12": 0.78, "X2": 0.38}
    base = card_picks(d)
    assert any(favors(r) == "home" for r in base["rows"])
    d["lineups"] = {"confirmed": True, "home": {"rotation": True}, "away": {"rotation": False}}
    cp = card_picks(d)
    assert cp["rotated"] == {"home"}
    assert not any(favors(r) == "home" for r in cp["rows"])
    assert any(favors(r) == "home" for r in cp["blocked"])
    assert all(not c["bet"].startswith(("П1", "1X")) for c in cp["combos_all"])


def test_hist_prob_from_segments(monkeypatch):
    from footy import cards
    monkeypatch.setattr(cards, "_segments", lambda: {
        ("football", "cards", "55-70"): {"n": 40, "won": 16, "exp": 24, "k": 0.7},
        ("football", "goals", "55-70"): {"n": 10, "won": 9, "exp": 6, "k": 1.3}})
    r = {"label": "ТМ 3.5 карт.", "prob": 0.6, "group": "cards"}
    p, n = cards.hist_prob(r)
    assert abs(p - 0.42) < 1e-9 and n == 40
    assert cards.hist_prob({"label": "ТБ 2.5", "prob": 0.6, "group": "goals"}) is None  # мало ставок
