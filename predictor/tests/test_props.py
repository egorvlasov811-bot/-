from footy import props
from footy.data.oddsapi import _collect, _merge_fair
from footy.service import format_text, market_rows, market_verdict


def test_nb_sums_to_one_and_poisson_limit():
    for disp in (5.0, 1e6):
        assert abs(sum(props.nb_pmf(k, 5.0, disp) for k in range(80)) - 1) < 1e-9
    dist = props.total_dist(5.0, 4.5, 12.0)
    assert abs(sum(dist) - 1) < 1e-6
    assert 0.45 < props.p_over(dist, 9.5) < 0.55


def test_load_counts_and_fit(tmp_path):
    p = tmp_path / "E0_2526.csv"
    rows = ["Date,HomeTeam,AwayTeam,HC,AC,HY,AY,HR,AR"]
    for i in range(160):
        h, a = ("Big", "Small") if i % 2 else ("Small", "Big")
        hc, ac = (8, 2) if h == "Big" else (3, 7)
        rows.append(f"{1 + i % 28:02d}/{1 + (i // 28) % 12:02d}/25,{h},{a},{hc},{ac},1,2,0,1")
    p.write_text("\n".join(rows))
    cards = props.load_counts([str(p)], "cards")
    assert (cards[0].hg, cards[0].ag) == (1, 3)          # жёлтые + красные
    m = props.fit(props.load_counts([str(p)], "corners"), "corners", ref="2026-01-01")
    pr = m.probs("Big FC", "Small")
    assert pr["known"] and pr["home"] > pr["away"]
    assert set(pr["over"]) == {"7.5", "8.5", "9.5", "10.5", "11.5"}


def test_fair_lines_and_main():
    f = props.fair_lines({"9.5": {"over": 2.05, "under": 1.78}, "8.5": {"over": 1.61, "under": 2.31}})
    assert abs(f["9.5"] - (1 / 2.05) / (1 / 2.05 + 1 / 1.78)) < 1e-9
    assert props.main_line(f) == "9.5"


def test_collect_props_markets():
    ev = {"home_team": "A", "away_team": "B", "bookmakers": [{"key": "pinnacle", "markets": [
        {"key": "alternate_totals_corners", "outcomes": [
            {"name": "Over", "point": 9.5, "price": 2.05}, {"name": "Under", "point": 9.5, "price": 1.78}]},
        {"key": "alternate_totals_cards", "outcomes": [
            {"name": "Over", "point": 4.5, "price": 2.12}, {"name": "Under", "point": 4.5, "price": 1.71}]}]}]}
    sharp = _collect(ev, "pinnacle")
    assert sharp["corners"]["9.5"] == {"over": 2.05, "under": 1.78}
    assert _merge_fair(sharp, {})["cards"]["4.5"]["under"] == 1.71


def _d():
    return {
        "home": "Valencia CF", "away": "Athletic Club", "competition": "PD",
        "competition_name": "Ла Лига", "kickoff": "2026-10-17T19:00:00Z",
        "1x2": {"home": 0.3, "draw": 0.3, "away": 0.4},
        "lambda": {"home": 1.1, "away": 1.4},
        "totals": {"1.5": {"over": 0.73, "under": 0.27}, "2.5": {"over": 0.46, "under": 0.54},
                   "3.5": {"over": 0.25, "under": 0.75}},
        "odds": {"totals": {"2.5": {"over": 2.30, "under": 1.80}}},
        "model_over25": 0.50, "btts": {"yes": 0.52}, "model_btts": 0.55,
        "team_totals": {"home": {"0.5": 0.67, "1.5": 0.31}, "away": {"0.5": 0.75, "1.5": 0.41}},
        "correct_scores": [["1:1", 0.14]],
        "props": {
            "corners": {"line": {"9.5": 0.46, "9": 0.5}, "main": "9.5",
                        "model": {"home": 4.8, "away": 5.2, "over": {"9.5": 0.52}}, "best": {}},
            "cards": {"line": {}, "main": None,
                      "model": {"home": 1.9, "away": 2.2, "over": {"3.5": 0.6, "4.5": 0.39}}, "best": {}}},
    }


def test_market_rows_skip_integer_lines_and_use_model_without_line():
    labels = [r["label"] for r in market_rows(_d())]
    assert "ТМ 9.5 угл." in labels and not any(" 9 угл." in x for x in labels)
    assert "ТБ 4.5 карт." in labels                    # линии нет — по модели
    assert "ИТБ 0.5 Валенсия" in labels


def test_verdict_and_text_focus_on_markets():
    v = "\n".join(market_verdict(_d()))
    assert "✅ <b>СОВЕТУЮ: ТБ 2.5 @ 2.30</b>" in v      # 0.46·2.30 = 1.058, модель 50%
    t = format_text(_d())
    assert "🚩 <b>Угловые</b> ≈ 10.0" in t and "линия 9.5: ТБ 46%" in t
    assert "линии нет — по модели" in t and "📊 <b>Исход</b>" in t
    assert "Угловые: 9.5: ТБ" in t


def test_combo_lines_win_plus_totals():
    from footy.service import combo_lines
    d = _d()
    d["props"]["cards"]["model"]["over"] = {"3.5": 0.5}
    txt = "\n".join(combo_lines(d))
    assert "🧩" in txt and "<b>Валенсия</b> победит (30%) и:" in txt
    # П2 0.4 × угловые ТМ 9.5 (1 − 0.46·1.01) → 1.01 / (0.4·0.5354)
    assert "угловых &lt;9.5 — 4.72" in txt
    assert "ж/к у соперника &lt;1.5" in txt
    assert combo_lines({"props": {}}) == []


def test_odds_keys_rotate_on_401():
    from footy.data.http import HttpClient
    from footy.data.oddsapi import OddsApiProvider
    seen = []

    def fetch(url, headers, params, timeout):
        seen.append(params["apiKey"])
        if params["apiKey"] == "old":
            return 401, None, None          # кредиты кончились
        return 200, [{"key": "soccer_epl", "active": True}], None

    p = OddsApiProvider("old, new", http=HttpClient(fetch=fetch, sleep=lambda s: None))
    assert p.sports() == [{"key": "soccer_epl", "active": True}]
    assert seen == ["old", "new"] and p.api_key == "new"
    p.sports()
    assert seen[-1] == "new"                # дальше сразу с рабочим ключом


def test_cache_key_ignores_api_key():
    from footy.data.http import _cache_key
    assert _cache_key("u", {"apiKey": "a", "x": 1}) == _cache_key("u", {"apiKey": "b", "x": 1})
