import sqlite3

import pytest

from footy import coupon, journal
from footy.digest import SCHEMA as DSCHEMA


def _d(home="Liverpool FC", away="Villarreal CF"):
    return {"home": home, "away": away, "lambda": {"home": 1.9, "away": 1.0},
            "1x2": {"home": 0.64, "draw": 0.20, "away": 0.16},
            "totals": {"2.5": {"over": 0.60, "under": 0.40}},
            "btts": {"yes": 0.59, "no": 0.41},
            "props": {"cards": {"line": {"2.5": 0.71, "3.5": 0.5}}}}


def _p(m, f):
    return sum(m[i][j] for i in range(len(m)) for j in range(len(m)) if f(i, j))


def test_fitted_matrix_matches_line():
    m = coupon.fitted_matrix(_d())
    assert _p(m, lambda i, j: i > j) == pytest.approx(0.64, abs=1e-3)
    assert _p(m, lambda i, j: i + j > 2.5) == pytest.approx(0.60, abs=1e-3)
    assert _p(m, lambda i, j: i > 0 and j > 0) == pytest.approx(0.59, abs=1e-3)


def test_combo_is_joint_not_product():
    d = _d()
    r = coupon.price_bet(d, coupon.parse_bet("Ливерпуль не проиграет и обе забьют", d), 1.90)
    assert r.legs == ["1X (Ливерпуль не проиграет)", "Обе забьют: да"]
    assert 0.40 < r.win < 0.59          # меньше любой ноги, но не произведение
    assert r.fair == pytest.approx(1 / r.win)
    assert r.ret == pytest.approx(r.win * 1.90)


def test_side_carries_to_team_total():
    d = _d()
    legs = coupon.parse_bet("Ливерпуль победа и инд. тотал > 1.5", d)
    assert legs[1].label.startswith("ИТБ Ливерпуль 1.5")


def test_whole_line_push():
    d = _d()
    r = coupon.price_bet(d, coupon.parse_bet("ТБ 3", d), 1.24)
    assert r.push > 0.1
    assert r.fair == pytest.approx((1 - r.push) / r.win)


def test_cards_leg_and_short_names():
    d = _d("Paris Saint-Germain FC", "FC Barcelona")
    legs = coupon.parse_bet("ПСЖ не проиграет и обе забьют", d)
    assert legs[0].label.startswith("1X")
    d = _d()
    r = coupon.price_bet(d, coupon.parse_bet("желтые карты > 2.5", d), 1.38)
    assert r.win == pytest.approx(0.71)


def test_split_price_and_match():
    assert coupon.split_price("ТБ 2.5") == ("ТБ 2.5", None)
    assert coupon.split_price("ТБ 2.5 1.57") == ("ТБ 2.5", 1.57)
    assert coupon.split_price("обе забьют - да 1,55") == ("обе забьют - да", 1.55)
    assert coupon.split_price("ТБ 3 @1.24") == ("ТБ 3", 1.24)
    assert coupon.split_match("Сабах Баку - Боруссия Дортмунд: П2 1.3")[:2] == \
        ("Сабах Баку", "Боруссия Дортмунд")


def test_team_score_russian():
    assert coupon.team_score("Ливерпуль", "Liverpool FC") > 0.9
    assert coupon.team_score("Ливерпуль", "Villarreal CF") < 0.5
    assert coupon.team_score("Боруссия Дортмунд", "Borussia Dortmund") > 0.9
    assert coupon.team_score("Манчестер Сити", "Manchester City FC") > \
        coupon.team_score("Манчестер Сити", "Manchester United FC")


class _Svc:
    def find_match(self, h, a):
        return _d() if "ливер" in h.lower() else None


def test_evaluate_express_and_errors():
    c = coupon.evaluate(_Svc(), "Ливерпуль - Вильярреал: П1 1.55\n"
                                "Ливерпуль - Вильярреал: желтые карты > 2.5 1.38\n"
                                "Арсенал - Челси: П1 2.0")
    assert len(c.bets) == 2 and len(c.errors) == 1
    assert c.price == pytest.approx(1.55 * 1.38)
    assert c.win == pytest.approx(c.bets[0].win * c.bets[1].win)
    text = coupon.render(c)
    assert "Экспресс ×2" in text and "не нашёл матч" in text


def test_picks_clv_uses_csv_closing_only():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(journal.SCHEMA)
    db.executescript(DSCHEMA)
    db.execute("INSERT INTO digest_items VALUES ('2026-10-18','pick','',1,'A — B','1X2','П1 (A)',2.0,0.5,NULL)")
    db.execute("INSERT INTO digest_items VALUES ('2026-10-18','pick','',2,'C — D','Тотал 2.5','ТБ 2.5',1.9,0.5,NULL)")
    db.execute("INSERT INTO results VALUES (1,'PL',2,0,0.55,0.25,0.20,0.5,'csv')")
    db.execute("INSERT INTO results VALUES (2,'CL',1,1,0.4,0.3,0.3,0.6,'snapshot')")
    s = journal.picks_clv(db)
    assert s["settled"] == 2 and s["hit"] == 0.5
    assert s["clv_n"] == 1 and s["clv"] == pytest.approx(2.0 * 0.55 - 1)
    assert "CLV" in journal.render_picks_clv(s)


def test_team_totals_respect_btts_line():
    import math
    from footy.service import _team_totals
    d = _d()
    d.update({"lambda": {"home": 0.85, "away": 2.57},
              "1x2": {"home": 0.08, "draw": 0.15, "away": 0.77},
              "totals": {"2.5": {"over": 0.65, "under": 0.35}},
              "btts": {"yes": 0.48, "no": 0.52}})
    tt = _team_totals(d)
    assert tt["home"]["0.5"] < 1 - math.exp(-0.85) - 0.02   # не завышаем аутсайдера
    assert tt["home"]["0.5"] >= 0.48                          # но не меньше ОЗ
