from footy import us_sgp
from footy import basketball as bb

# 2x2: (0:0)=0.25 (0:1)=0.25 (1:0)=0.25 (1:1)=0.25, ot_home=0.5
M60 = [[0.25, 0.25], [0.25, 0.25]]


def test_nhl_final_matrix_ot_branches():
    mf = us_sgp.nhl_final_matrix(M60, 0.5)
    assert mf[1][0] == 0.375        # 1:0 = своя ячейка + половина 0:0
    assert mf[0][1] == 0.375
    assert mf[2][1] == 0.125        # 1:1 -> ОТ в пользу хозяев
    assert mf[1][2] == 0.125
    assert abs(sum(sum(r) for r in mf) - 1.0) < 1e-9


def test_nhl_sgp_exact_joint():
    res = us_sgp.nhl_sgp(M60, 0.5, [("reg1x2", "draw"), ("ml", "home")])
    # ветки 0:0->1:0 и 1:1->2:1: игра вничью в основное + победа с ОТ
    assert abs(res.joint_prob - 0.25) < 1e-9
    assert abs(dict((l, p) for l, p in res.legs)["reg1x2 draw"] - 0.5) < 1e-9
    assert abs(dict((l, p) for l, p in res.legs)["ml home"] - 0.5) < 1e-9
    assert res.naive_prob == 0.5 * 0.5


def test_nhl_sgp_nested_totals():
    res = us_sgp.nhl_sgp(M60, 0.5, [("regtot", "over", "0.5"), ("regtot", "over", "1.5")])
    assert abs(res.joint_prob - 0.25) < 1e-9    # совпадает с сильной ногой
    res2 = us_sgp.nhl_sgp(M60, 0.5, [("ml", "home"), ("totals", "over", "0.5")])
    assert abs(res2.joint_prob - 0.5) < 1e-9    # тотал 0.5 больше — не режет


def test_nba_sgp_independent_product():
    pred = {"pts_home": 112, "pts_away": 110, "margin": 2.0, "total": 222,
            "p_home": bb._phi(2 / 12), "sigma": 12.0, "sigma_t": 18.0}

    class M:
        p_cover = bb.NbaModel.p_cover
        p_over = bb.NbaModel.p_over
        p_team_over = bb.NbaModel.p_team_over

    res = us_sgp.nba_sgp(pred, [("ml", "home"), ("totals", "over", "220.5")], M())
    p_over = M.p_over(M(), pred, 220.5)
    assert abs(res.joint_prob - pred["p_home"] * p_over) < 1e-9
    assert res.naive_prob == res.joint_prob     # модель независима
    res2 = us_sgp.nba_sgp(pred, [("spreads", "away", "5.5"), ("team", "home", "over", "115.5")],
                          M(), book_odds=3.0)
    assert res2.book_odds == 3.0 and res2.ev is not None and res2.kelly is not None


def test_sgp_rejects_single_leg():
    import pytest
    with pytest.raises(ValueError):
        us_sgp.nhl_sgp(M60, 0.5, [("ml", "home")])


def test_cli_parser_builds():
    """Регрессия: парсер CLI собирается со всеми подкомандами (sgp/nba-journal)."""
    from footy.cli import build_parser
    p = build_parser()
    a = p.parse_args(["sgp-nhl", "Toronto", "Boston", "--pick", "ml:home",
                      "--pick", "totals:over:5.5"])
    assert a.sport == "nhl" and len(a.pick) == 2
    b = p.parse_args(["nba-journal", "report"])
    assert b.action == "report"
