from footy import theory as th


def test_kelly_stake():
    assert th.kelly(0.6, 2.0) > 0 and th.kelly(0.5, 1.9) == 0
    s, why = th.kelly_stake(0.6, 2.0, 2000)            # Келли 20% → ¼ = 5%, потолок 3%
    assert s == 60 and "Келли" in why
    s, why = th.kelly_stake(0.70, 1.40, 2000)          # −2%: фикс 1%
    assert s == 20 and "фикс" in why
    assert th.kelly_stake(0.5, 1.5, 2000) is None       # −25% — не ставим
    assert th.kelly_stake(0.6, 2.0, None) is None
    assert th._human(300) == 290


def test_shrink():
    assert abs(th.shrink(0.40, 0.70, 10) - 0.625) < 1e-9
    assert abs(th.shrink(0.40, 0.70, 3000) - 0.403) < 0.001


def test_streaks():
    st = th.streaks([0.7] * 100, 6)
    assert 2 <= st["median"] <= 5 and st["p_current"] < 0.2
    assert th.current_streak([1, 0, 0.5, 0]) == 2


def test_clv_and_shading():
    rows = [{"price": 1.50, "close_price": 1.40}, {"price": 1.40, "close_price": 1.50}]
    c = th.clv(rows)
    assert c["n"] == 2 and c["beat"] == 0.5
    assert th.side_class("ТМ (3.5)", 0.6) == "меньше"
    assert th.side_class("П1", 0.7) == "фаворит"
    assert th.side_class("Фора Utah Mammoth +2 (осн. время)", 0.83) == "фаворит"
    rs = [{"bet": "П2", "prob": 0.3, "price": 3.2, "result": 0}] * 10
    (k, n, m, a, e), = th.shading(rs)
    assert k == "аутсайдер" and abs(m - 0.04) < 1e-9


def test_correlated():
    w = th.correlated([("Тампа", "Виннипег"), ("Тампа", "Виннипег"), ("Даллас", "Монреаль")])
    assert any("дважды" in x for x in w)
    w = th.correlated([("Ливерпуль", "Челси"), ("Арсенал", "Ливерпуль")])
    assert any("двух событиях" in x for x in w)


def test_side_class_edge_cases():
    assert th.side_class("Победа Tampa Bay Lightning (с ОТ)", 0.69) == "фаворит"
    assert th.side_class("Ж/К ТБ (3.5)", 0.5) == "карточки/угловые"
    assert th.side_class("Обе забьют — да", 0.6) == "обе забьют"
