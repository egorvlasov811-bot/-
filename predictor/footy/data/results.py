"""Итоги сыгранных матчей для проверки прогнозов (архив footy.picks).

Футбол — API-Football (бесплатный тариф): список матчей на дату со счётом —
1 запрос на день; жёлтые/красные/угловые — /fixtures/statistics, 1 запрос на
матч и только когда в архиве есть ставка на карточки/угловые. Суточный лимит
общий с составами (lineups.LineupSource._budget_ok).
НХЛ и НБА — открытое табло ESPN (без ключа).
Всё сыгранное кэшируется на диске навсегда.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional

from . import history
from .lineups import LineupSource

DIR = os.path.join(history.DEFAULT_DIR, "results")
FINISHED = {"FT", "AET", "PEN"}
ESPN = "https://site.api.espn.com/apis/site/v2/sports/{}/scoreboard"
ESPN_SPORT = {"hockey": "hockey/nhl", "basketball": "basketball/nba"}


def _default_get(url: str, params: dict) -> dict:
    import requests
    r = requests.get(url, params=params, timeout=20)
    r.raise_for_status()
    return r.json()


def _read(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


class Results:
    def __init__(self, directory: str = DIR, api: Optional[LineupSource] = None,
                 get: Callable[[str, dict], dict] = _default_get,
                 today: Callable[[], date] = lambda: datetime.now(timezone.utc).date()):
        self.dir = directory
        self.api = api if api is not None else LineupSource()
        self.get = get
        self.today = today

    # ------------------------------------------------------------ футбол
    def football_day(self, day: str) -> List[dict]:
        """Матчи даты (UTC): id, home, away, utc, status, hg, ag, league."""
        path = os.path.join(self.dir, f"fb_{day}.json")
        cached = _read(path)
        if cached is not None:
            return cached
        data = self.api._api("/fixtures", {"date": day})
        if data is None:
            return []
        out = [{"id": x["fixture"]["id"], "utc": x["fixture"]["date"],
                "status": x["fixture"]["status"]["short"],
                "home": x["teams"]["home"]["name"], "away": x["teams"]["away"]["name"],
                "hg": x["goals"]["home"], "ag": x["goals"]["away"],
                "league": x["league"]["name"]}
               for x in data.get("response", [])]
        # прошедший день целиком — навсегда; текущий не кэшируем
        if day < self.today().isoformat():
            _write(path, out)
        return out

    def football_stats(self, fixture_id: int) -> Optional[dict]:
        """{'yc': жёлтые, 'rc': красные, 'corners': угловые} — суммы обеих команд."""
        path = os.path.join(self.dir, f"fbstat_{fixture_id}.json")
        cached = _read(path)
        if cached is not None:
            return cached
        data = self.api._api("/fixtures/statistics", {"fixture": fixture_id})
        resp = (data or {}).get("response") or []
        if len(resp) != 2:
            return None
        out = {"yc": 0, "rc": 0, "corners": 0}
        names = {"Yellow Cards": "yc", "Red Cards": "rc", "Corner Kicks": "corners"}
        for t in resp:
            for s in t.get("statistics") or []:
                k = names.get(s.get("type"))
                if k:
                    out[k] += int(s.get("value") or 0)
        _write(path, out)
        return out

    # ------------------------------------------------------------ НХЛ / НБА
    def us_day(self, sport: str, day: str) -> List[dict]:
        """Матчи ESPN за дату (по времени США): home, away, hg, ag, final."""
        path = os.path.join(self.dir, f"{sport}_{day}.json")
        cached = _read(path)
        if cached is not None:
            return cached
        data = self.get(ESPN.format(ESPN_SPORT[sport]), {"dates": day.replace("-", "")})
        out = []
        for e in data.get("events", []):
            comp = (e.get("competitions") or [{}])[0]
            side = {c.get("homeAway"): c for c in comp.get("competitors", [])}
            if "home" not in side or "away" not in side:
                continue
            final = ((e.get("status") or {}).get("type") or {}).get("completed", False)
            out.append({"home": side["home"]["team"]["displayName"],
                        "away": side["away"]["team"]["displayName"],
                        "utc": e.get("date"), "final": bool(final),
                        "hg": int(side["home"].get("score") or 0),
                        "ag": int(side["away"].get("score") or 0)})
        if out and all(g["final"] for g in out):
            _write(path, out)
        return out


def candidate_days(kickoff: str, spread: int = 1) -> List[str]:
    """Дата матча ± spread дней (для ставок, где известен только день)."""
    try:
        d = datetime.fromisoformat(kickoff.replace("Z", "+00:00")).date()
    except (ValueError, AttributeError):
        d = date.fromisoformat(kickoff[:10])
    return [(d + timedelta(days=k)).isoformat() for k in sorted(range(-spread, spread + 1), key=abs)]
