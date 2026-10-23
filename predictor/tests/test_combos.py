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
