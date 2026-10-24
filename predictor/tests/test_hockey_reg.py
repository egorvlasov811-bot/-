"""НХЛ: рынки основного времени по линии, роспись Пари, расчёт и журнал по рынкам."""

from footy import hockey as hk
from footy import hockey_journal as hj
from footy.data import rubk
from footy.picks import _reg_score, settle_us
from footy.us_ru import _price

from tests.test_hockey import _league


def _model():
    return hk.HockeyModel(_league(), "2026-01-01", hk.HockeyParams(prior_games=1))


def test_fit_to_line_reproduces_pinnacle_ml_and_total():
    m = _model()
    lh, la = hk.fit_to_line(m, 3.0, 3.0, 0.62, (5.5, 0.47))
    mat = m.matrix(lh, la)
    n = len(mat)
    reg_h = sum(mat[i][j] for i in range(n) for j in range(i))
    tie = sum(mat[i][i] for i in range(n))
    assert abs(reg_h + tie * m.p.ot_home - 0.62) < 1e-3
    assert abs(hk.over_line(mat, 5.5, with_ot=True) - 0.47) < 1e-3
    assert lh > la


def test_reg_markets_consistent():
    r = hk.reg_markets(_model().matrix(3.2, 2.6))
    x = r[("reg1x2", "home")] + r[("reg1x2", "draw")] + r[("reg1x2", "away")]
    assert abs(x - 1) < 1e-9
    assert abs(r[("regtot", "over", "5.5")] + r[("regtot", "under", "5.5")] - 1) < 1e-9
    # целая линия: шанс без возврата, тоже в сумме 1
    assert abs(r[("regtot", "over", "6")] + r[("regtot", "under", "6")] - 1) < 1e-9
    assert r[("regsp", "home", "-1.5")] < r[("reg1x2", "home")] < r[("regdc", "1X")]
    assert r[("team", "home", "over", "2.5")] > r[("team", "away", "over", "2.5")]
    assert hk.reg_label(("team", "away", "over", "2.5"), "A", "B") == "B ИТБ 2.5 (осн. время)"
    assert hk.reg_label(("regsp", "home", "-1"), "A", "B") == "Фора A -1 (осн. время)"


def test_parse_reg_and_price():
    fs = [{"f": 921, "v": 2.3}, {"f": 922, "v": 4.15}, {"f": 923, "v": 2.65},
          {"f": 1733, "pt": "5", "v": 1.5}, {"f": 1734, "pt": "5", "v": 2.5},
          {"f": 1672, "pt": "-1", "v": 2.6}, {"f": 1675, "pt": "+1", "v": 1.47},
          {"f": 1815, "pt": "2.5", "v": 1.63}, {"f": 1816, "pt": "2.5", "v": 2.2},
          {"f": 7035, "v": 1.8}, {"f": 7036, "v": 2.0}]
    odds = rubk.parse_us_factors(fs, rubk.HOCKEY)
    assert odds["ml"] == {"home": 1.8, "away": 2.0}
    assert "5" not in (odds.get("totals") or {})          # целый тотал — не «с ОТ»
    assert _price(odds, ("reg1x2", "draw")) == 4.15
    assert _price(odds, ("regtot", "over", "5")) == 1.5
    assert _price(odds, ("regsp", "home", "-1")) == 2.6
    assert _price(odds, ("regsp", "away", "1")) == 1.47
    assert _price(odds, ("team", "home", "over", "2.5")) == 1.63
    assert _price(odds, ("team", "home", "under", "2.5")) == 2.2


def test_settle_regulation_labels():
    reg = _reg_score({"hg": 3, "ag": 2, "ot": True})          # 2:2 за 60 минут
    assert reg == (2, 2)
    assert _reg_score({"hg": 3, "ag": 2}) is None              # старый кэш без ОТ
    s = lambda b: settle_us(b, "Филадельфия", "Анахайм", 3, 2, reg)
    assert s("Ничья (осн. время)") == 1.0
    assert s("Победа Анахайм (осн. время)") == 0.0
    assert s("Победа Филадельфия (осн. время)") == 0.0
    assert s("Анахайм не проиграет (осн. время)") == 1.0
    assert s("ТБ 4.5 (осн. время)") == 0.0
    assert s("ТБ 4.5") == 1.0                                  # с ОТ
    assert s("Филадельфия ИТБ 1.5 (осн. время)") == 1.0
    assert s("Фора Анахайм +0 (осн. время)") == 0.5                # возврат
    assert settle_us("ТБ 4.5 (осн. время)", "A", "B", 3, 2, None) is None


def test_journal_outcome_and_key():
    assert hj.outcome("regtot", "over", "4.5", 3, 2, "OT") == -1   # 2:2 = 4
    assert hj.outcome("totals", "over", "4.5", 3, 2, "OT") == 1
    assert hj.outcome("reg1x2", "draw", "", 3, 2, "SO") == 1
    assert hj.outcome("regsp", "home", "0", 3, 2, "OT") == 0          # возврат
    assert hj.outcome("team", "away_over", "1.5", 1, 4, "REG") == 1

    class B:
        key = ("team", "home", "over", "2.5")
    assert hj._key(B()) == ("team", "home_over", "2.5")


def test_empty_net_shift_moves_one_goal_margins():
    import dataclasses
    p0 = dataclasses.replace(hk.HockeyParams(), en_shift=(0.0, 0.0, 0.0))
    m0 = hk.HockeyModel(_league(), "2026-01-01", p0).matrix(3.1, 2.8)
    m1 = _model().matrix(3.1, 2.8)

    def margin(m, k):
        return sum(m[i][j] for i in range(len(m)) for j in range(len(m)) if abs(i - j) == k)
    assert margin(m1, 1) < margin(m0, 1) * 0.7
    assert margin(m1, 3) > margin(m0, 3)
    assert abs(margin(m1, 0) - margin(m0, 0)) < 1e-9          # ничьи не трогаем
    win = lambda m: sum(m[i][j] for i in range(len(m)) for j in range(i))
    assert abs(win(m1) - win(m0)) < 1e-9                         # победитель тот же


def test_watch_implied_reg_and_bank_goalie_gate():
    import json
    from footy import vbank
    from footy.watch import implied
    odds = {"reg": {"totals": {"5": {"over": 1.5, "under": 2.5}},
                    "1x2": {"home": 2.3, "draw": 4.15, "away": 2.65}}}
    q = implied(odds, {"k": "us", "key": ["regtot", "over", "5"]})
    assert abs(q - (1 / 1.5) / (1 / 1.5 + 1 / 2.5)) < 1e-9
    q = implied(odds, {"k": "us", "key": ["regdc", "X2"]})
    assert 0.5 < q < 0.7
    assert vbank.goalies_ok({"sport": "football"})
    assert not vbank.goalies_ok({"sport": "hockey", "ref": json.dumps({"conf": False})})
    assert vbank.goalies_ok({"sport": "hockey", "ref": json.dumps({"conf": True})})


def test_fit_integer_total_line_excludes_push():
    m = _model()
    lh, la = hk.fit_to_line(m, 3.0, 3.0, 0.55, (6.0, 0.48))
    mat = m.matrix(lh, la)
    assert abs(hk.over_ratio(mat, 6.0, with_ot=True) - 0.48) < 1e-3
    assert hk.over_line(mat, 6.0, with_ot=True) < 0.45     # без возврата шанс ниже
    assert 5.0 < lh + la < 6.5


def test_repick_uses_pari_price_and_playable_tier():
    from types import SimpleNamespace as NS
    from footy import us_ru
    from footy.hockey_service import HBet, bet_verdict
    pin = {"pinnacle": {"totals": {"6.5": {"over": 2.1, "under": 1.8}},
                        "ml": {"home": 1.75, "away": 2.2}}}
    foreign = HBet("ТБ 6.5", 0.48, 2.15, 2.0, 0.5, ("totals", "over", "6.5"))   # coolbet
    ml = HBet("Победа A (с ОТ)", 0.55, 1.85, 1.8, 0.56, ("ml", "home"))
    ml.ru, ml.ru_book = 1.80, "pari"                      # −1% — «можно»
    reg = HBet("ТБ 5 (осн. время)", 0.68, None, None, 0.66, ("regtot", "over", "5"))
    reg.ru, reg.ru_book = 1.40, "pari"                    # −4.8% — нет
    v = NS(bets=[foreign, ml, reg], picks=[(foreign, "средняя")], per_book=pin,
           fitted=True, likely=None)
    assert us_ru.repick(v, lambda b, ev: "средняя")
    assert [(b.label, c) for b, c in v.picks] == [("Победа A (с ОТ)", "можно (маржа Пари)")]
    text = "\n".join(bet_verdict(v))
    assert "МОЖНО: Победа A (с ОТ) @ 1.80</b> (Пари)" in text
    assert "у зарубежных контор: ТБ 6.5 @ 2.15" in text
    ml.ru = 1.95                                          # +7% — советую по Пари
    us_ru.repick(v, lambda b, ev: "средняя")
    assert v.picks[0][0] is ml and v.picks[0][1] == "средняя"
