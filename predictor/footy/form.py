"""Форма клуба по его чемпионату: последние матчи из CSV football-data.co.uk.

Работает для всех скачанных лиг (топ-лиги + EXTRA: Бельгия, Греция, Турция,
Шотландия, Австрия, Дания, Норвегия, Швеция, Швейцария, Польша, Румыния,
Финляндия, Ирландия) — то есть и для многих клубов ЛЕ/ЛК. Только информация:
в вероятности форма входит через рейтинги, отдельно не добавляется.
"""

from __future__ import annotations

import csv
import os
from datetime import datetime
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

from . import teams as tm
from .data import history


def _date(s: str) -> Optional[str]:
    for f in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, f).date().isoformat()
        except ValueError:
            pass
    return None


@lru_cache(maxsize=4)
def _index(directory: str, stamp: str) -> Tuple[Dict[str, List[tuple]], Dict[str, str]]:
    """{команда: [(дата, соперник, дома?, забил, пропустил)]}, {команда: лига}.
    Берём два последних сезона каждой лиги. stamp — для сброса кэша раз в день."""
    games: Dict[str, List[tuple]] = {}
    league: Dict[str, str] = {}
    seasons = history.recent_seasons(2)
    codes = [l.csv for l in list(history.LEAGUES.values()) + list(history.EXTRA.values()) if l.csv]
    for code in codes:
        for s in seasons:
            path = history.season_path(code, s, directory)
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8-sig", errors="ignore") as f:
                for r in csv.DictReader(f):
                    try:
                        d = _date(r["Date"])
                        h, a = r["HomeTeam"], r["AwayTeam"]
                        hg, ag = int(r["FTHG"]), int(r["FTAG"])
                    except (KeyError, ValueError, TypeError):
                        continue
                    if not d:
                        continue
                    games.setdefault(h, []).append((d, a, True, hg, ag))
                    games.setdefault(a, []).append((d, h, False, ag, hg))
                    league[h] = league[a] = code
    for g in games.values():
        g.sort()
    return games, league


def team_form(team: str, n: int = 5, directory: str = history.DEFAULT_DIR) -> Optional[dict]:
    """Последние n матчей чемпионата: строка «ВВНПВ», счёт, голы за 10 матчей."""
    games, league = _index(directory, datetime.now().strftime("%Y-%m-%d"))
    hit = tm.best_match(team, games, threshold=0.85)
    if not hit:
        return None
    g = games[hit]
    last = g[-n:]
    marks = "".join("В" if gf > ga else "Н" if gf == ga else "П" for _, _, _, gf, ga in last)
    ten = g[-10:]
    return {"team": hit, "league": league.get(hit, ""), "marks": marks,
            "last": [{"date": d, "opp": o, "home": hm, "gf": gf, "ga": ga}
                     for d, o, hm, gf, ga in reversed(last)],
            "gf10": sum(x[3] for x in ten) / len(ten), "ga10": sum(x[4] for x in ten) / len(ten),
            "n10": len(ten), "updated": g[-1][0]}
