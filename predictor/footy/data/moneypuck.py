"""Вратари NHL по MoneyPuck: GSAx — сколько голов вратарь «спас» сверх
ожидаемого по качеству бросков (xGoals − пропущено).

% отражённых зависит от защиты перед вратарём, GSAx — нет, поэтому это
честнее для оценки стартового вратаря. Данные: moneypuck.com/data.htm
(некоммерческое использование, с указанием источника). Сезон в файлах
MoneyPuck — год начала (2026 = 2026/27). Кэш на диске 12 часов.

Только информация и уверенность в ставке (как и % отражённых): без истории
стартовых вратарей поправку к вероятностям не проверить walk-forward.
"""

from __future__ import annotations

import csv
import io
import os
import time
import unicodedata
from datetime import date
from typing import Callable, Dict, Optional

from . import history

URL = "https://moneypuck.com/moneypuck/playerData/seasonSummary/{season}/regular/goalies.csv"
TTL = 12 * 3600
PREV_WEIGHT = 0.5        # прошлый сезон — с половинным весом (меньше актуален)
MIN_MINUTES = 300        # меньше — GSAx почти шум
SOURCE = "MoneyPuck"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().replace(".", "").strip()


def _default_get(url: str) -> str:
    import requests
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 footy"})
    r.raise_for_status()
    return r.text


def season_of(d: date) -> int:
    return d.year if d.month >= 9 else d.year - 1


class MoneyPuck:
    def __init__(self, directory: str = os.path.join(history.DEFAULT_DIR, "moneypuck"),
                 get: Callable[[str], str] = _default_get, today: Callable[[], date] = date.today,
                 clock: Callable[[], float] = time.time):
        self.dir = directory
        self.get = get
        self.today = today
        self.clock = clock
        self._mem: Dict[int, Dict[str, dict]] = {}

    def season(self, season: int) -> Dict[str, dict]:
        """{имя: {gp, minutes, xg, goals}} — ситуация «all»."""
        if season in self._mem:
            return self._mem[season]
        path = os.path.join(self.dir, f"goalies_{season}.csv")
        fresh = os.path.isfile(path) and (
            season < season_of(self.today()) or self.clock() - os.path.getmtime(path) < TTL)
        text = None
        if fresh:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        else:
            try:
                text = self.get(URL.format(season=season))
                os.makedirs(self.dir, exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            except Exception:
                if os.path.isfile(path):
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
        out = {}
        for r in csv.DictReader(io.StringIO(text or "")):
            if r.get("situation") != "all":
                continue
            try:
                out[_norm(r["name"])] = {"name": r["name"], "team": r.get("team", ""),
                                         "gp": int(float(r["games_played"])),
                                         "minutes": float(r["icetime"]) / 60,
                                         "xg": float(r["xGoals"]), "goals": float(r["goals"])}
            except (KeyError, ValueError):
                continue
        self._mem[season] = out
        return out

    def _find(self, table: Dict[str, dict], name: str) -> Optional[dict]:
        n = _norm(name)
        if n in table:
            return table[n]
        last = n.split()[-1] if n else ""
        first = n[:1]
        hits = [v for k, v in table.items() if k.split()[-1] == last and k[:1] == first]
        return hits[0] if len(hits) == 1 else None

    def goalie(self, name: str) -> Optional[dict]:
        """GSAx текущего сезона и взвешенный GSAx/60 с прошлым сезоном."""
        s = season_of(self.today())
        cur = self._find(self.season(s), name)
        prev = self._find(self.season(s - 1), name)
        if not cur and not prev:
            return None
        num = den = 0.0
        for row, w in ((cur, 1.0), (prev, PREV_WEIGHT)):
            if row:
                num += w * (row["xg"] - row["goals"])
                den += w * row["minutes"]
        return {"gsax": round(cur["xg"] - cur["goals"], 1) if cur else None,
                "gp": cur["gp"] if cur else 0,
                "gsax60": round(num / den * 60, 2) if den >= MIN_MINUTES else None,
                "minutes": den}
