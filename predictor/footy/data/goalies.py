"""Стартовые вратари NHL (DailyFaceoff) и back-to-back по расписанию.

Официальный API NHL до начала матча вратаря не называет. DailyFaceoff
публикует ожидаемых стартовых со статусом: Confirmed (клуб подтвердил),
Likely / Expected (инсайд), без статуса — прогноз сайта. Страница — Next.js,
данные лежат в JSON __NEXT_DATA__. Кэш на диске 15 минут.

Это информация, а не поправка модели: без истории стартовых вратарей влияние
на вероятности не проверить walk-forward, поэтому вратари только меняют
уверенность в ставке и показываются в разборе.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import date
from typing import Callable, Dict, List, Optional

from . import history

URL = "https://www.dailyfaceoff.com/starting-goalies/{day}"
TTL = 900
LEAGUE_SV = 0.900   # средний % отражённых в NHL последних сезонов


@dataclass
class Goalie:
    name: str
    status: str            # confirmed | likely | projected
    sv: Optional[float]    # % отражённых в сезоне (0.905)
    gaa: Optional[float]
    games: int = 0
    gsax: Optional[float] = None     # MoneyPuck: спасено сверх ожидаемого за сезон
    gsax60: Optional[float] = None   # на 60 минут, с прошлым сезоном (вес 0.5)

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"


def _status(s: Optional[str]) -> str:
    s = (s or "").lower()
    if "confirm" in s:
        return "confirmed"
    if "likely" in s or "expected" in s:
        return "likely"
    return "projected"


def _num(x) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _goalie(row: dict, side: str) -> Optional[Goalie]:
    name = row.get(f"{side}GoalieName")
    if not name:
        return None
    games = sum(int(row.get(f"{side}Goalie{k}") or 0)
                for k in ("Wins", "Losses", "OvertimeLosses"))
    return Goalie(name, _status(row.get(f"{side}NewsStrengthName")),
                  _num(row.get(f"{side}GoalieSavePercentage")),
                  _num(row.get(f"{side}GoalieGoalsAgainstAvg")), games)


def parse_page(html: str) -> Dict[tuple, tuple]:
    """{(хозяева, гости): (вратарь хозяев, вратарь гостей)} со страницы дня."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return {}
    try:
        rows = json.loads(m.group(1))["props"]["pageProps"]["data"] or []
    except (ValueError, KeyError, TypeError):
        return {}
    return {(r.get("homeTeamName", ""), r.get("awayTeamName", "")):
            (_goalie(r, "home"), _goalie(r, "away")) for r in rows}


def _get(url: str) -> str:
    import requests
    r = requests.get(url, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128 Safari/537.36"})
    r.raise_for_status()
    return r.text


class GoalieSource:
    def __init__(self, directory: str = history.DEFAULT_DIR,
                 get: Callable[[str], str] = _get):
        self.dir = os.path.join(directory, "goalies")
        self.get = get

    def day(self, d: date) -> Dict[tuple, tuple]:
        """Пары вратарей на день (дата NHL, т.е. по восточному времени)."""
        path = os.path.join(self.dir, f"{d.isoformat()}.html")
        if os.path.isfile(path) and time.time() - os.path.getmtime(path) < TTL:
            with open(path, encoding="utf-8") as f:
                return parse_page(f.read())
        try:
            html = self.get(URL.format(day=d.isoformat()))
        except Exception:
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    return parse_page(f.read())
            return {}
        os.makedirs(self.dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        return parse_page(html)

    def for_game(self, home: str, away: str, d: date) -> Optional[tuple]:
        from .. import teams as tm
        best, score = None, 0.0
        for (h, a), pair in self.day(d).items():
            sh, sa = tm.similarity(home, h), tm.similarity(away, a)
            if sh >= 0.75 and sa >= 0.75 and sh + sa > score:
                best, score = pair, sh + sa
        return best


def played_on(games: List, team: str) -> bool:
    """Играла ли команда в этом списке матчей (для back-to-back)."""
    return any(team in (g.home, g.away) for g in games)


def mp_starter(puck, team_abbr: str, season: int) -> Optional[str]:
    """Прокси «стартер MoneyPuck»: вратарь команды с наибольшим gp сезона.
    MoneyPuck отдаёт только сезонные агрегаты (дневных стартов у него нет),
    поэтому лидер по матчам — ближайшая честная замена «день-стартового»."""
    try:
        rows = [v for v in puck.season(season).values()
                if v.get("team") == team_abbr]
    except Exception:
        return None
    if not rows:
        return None
    return max(rows, key=lambda v: v.get("gp") or 0).get("name")


MIN_GP_REAL = 5      # меньше — вратарь не «реальный» кандидат в топ-2 (мусор/вызов)
TOP_GP = 2


def disagree(df_name: Optional[str], mp_name: Optional[str],
             confirmed: int = 0, roster: Optional[List[dict]] = None) -> Optional[str]:
    """Денойз расхождения DF × MoneyPuck. Только при confirmed=0 (при 1 DF
    авторитетен на день). DF-вратарь в топ-2 команды по gp сезона (gp>=5) —
    platoon/backup, ожидаемое расхождение → None. Не в топ-2 (вызов/трейд/
    аномалия) или имя не матчится ни на одного MP-вратаря (fail-open) →
    предупреждение-аномалия. Подмены имён и правки EV нет."""
    if confirmed or not df_name or not mp_name:
        return None
    from .moneypuck import _norm
    if _norm(df_name) == _norm(mp_name):
        return None
    if roster is not None:
        real = sorted((r for r in roster if (r.get("gp") or 0) >= MIN_GP_REAL),
                      key=lambda r: -(r.get("gp") or 0))[:TOP_GP]
        if _norm(df_name) in {_norm(r.get("name") or "") for r in real}:
            return None
        return (f"⚠️ DF ставит {df_name} — его нет в топ-2 по gp у MP "
                f"(проверь: вызов/трейд/травма)")
    return (f"DF прогнозирует {df_name}, сезонный лидер MP {mp_name} — "
            f"подтвердится за 1–2 ч до матча")
