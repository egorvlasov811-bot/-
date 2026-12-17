"""Вратари DailyFaceoff привязаны к строке матча (home/away), а не к общему
списку: вратарь одной команды не должен «протекать» в снимок другой.
Регрессия на подозрение «Hellebuyck в NJD»: в сезоне 2026/27 он действительно
вратарь NJD (MoneyPuck team=NJD), поэтому фикс маппинга не нужен — нужна
гарантия, что парсер берёт вратарей из своей строки."""
import json
from datetime import date

from footy.data.goalies import GoalieSource


def _page(rows):
    data = {"props": {"pageProps": {"data": rows}}}
    return ('<script id="__NEXT_DATA__" type="application/json">'
            + json.dumps(data) + "</script>")


def _row(h, a, gh, ga):
    return {"homeTeamName": h, "awayTeamName": a,
            "homeGoalieName": gh, "awayGoalieName": ga,
            "homeNewsStrengthName": None, "awayNewsStrengthName": None}


def test_goalies_bound_to_match_row(tmp_path):
    rows = [_row("Winnipeg Jets", "Montreal Canadiens",
                 "Connor Hellebuyck", "Sam Montembeault"),
            _row("New Jersey Devils", "Toronto Maple Leafs",
                 "Jake Allen", "Anthony Stolarz")]
    src = GoalieSource(directory=str(tmp_path), get=lambda url: _page(rows))
    d = date(2026, 12, 17)
    njd = src.for_game("New Jersey Devils", "Toronto Maple Leafs", d)
    assert njd[0].name == "Jake Allen"          # вратарь NJD, не Hellebuyck
    assert njd[1].name == "Anthony Stolarz"     # вратарь TOR
    assert njd[0].status == "projected"
    wpg = src.for_game("Winnipeg Jets", "Montreal Canadiens", d)
    assert wpg[0].name == "Connor Hellebuyck"   # его строка — WPG
    # команды нет на странице дня — не подставляем чужих вратарей
    assert src.for_game("Boston Bruins", "Chicago Blackhawks", d) is None
