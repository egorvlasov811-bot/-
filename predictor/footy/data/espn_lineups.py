"""Составы и «основа» команд из ESPN — для лиг вне топ-5 (бесплатно, без ключа).

ESPN отдаёт по матчу (summary?event=) стартовый состав с отметкой starter (за
~час до начала) и пять последних игр каждой команды (lastFiveGames). Основа =
кто выходил в старте хотя бы в MIN_STARTS из LAST_MATCHES последних матчей;
вклад в атаку — доля в голах+передачах за эти матчи (у ESPN нет xG), с
минимальной долей, чтобы основной защитник тоже что-то значил.

Кэш: сыгранные матчи — навсегда, табло дня — DAY_TTL, разбор будущего матча —
EMPTY_TTL (составы ещё могут появиться).
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional

from . import history
from .lineups import MIN_STARTS, LAST_MATCHES, REGULARS, Regular, SideLineup, compare
from .results import ESPN_LEAGUES, ESPN_SOCCER

DIR = os.path.join(history.DEFAULT_DIR, "espn_lineups")
DAY_TTL = 1800
EMPTY_TTL = 600
MIN_SHARE = 0.03          # минимальный «вклад» основного игрока без голов/передач


def _default_get(url: str, params: dict) -> dict:
    import requests
    r = requests.get(url, params=params, timeout=20)
    r.raise_for_status()
    return r.json()


class EspnLineups:
    def __init__(self, directory: str = DIR, get: Callable[[str, dict], dict] = _default_get,
                 clock: Callable[[], float] = time.time, leagues=ESPN_LEAGUES):
        self.dir, self.get, self.clock, self.leagues = directory, get, clock, leagues

    # ------------------------------------------------------------ кэш
    def _cached(self, name: str, ttl: Optional[float], fetch):
        path = os.path.join(self.dir, name)
        if os.path.isfile(path) and (ttl is None or self.clock() - os.path.getmtime(path) < ttl):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        data = fetch()
        if data is not None:
            os.makedirs(self.dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)
        return data

    def _summary(self, lg: str, eid: str, final: bool) -> Optional[dict]:
        def fetch():
            d = self.get(ESPN_SOCCER.format(lg, "summary"), {"event": eid})
            return {"rosters": d.get("rosters") or [], "last5": d.get("lastFiveGames") or []}
        return self._cached(f"sum_{lg}_{eid}.json", None if final else EMPTY_TTL, fetch)

    def _day(self, lg: str, day: str) -> List[dict]:
        def fetch():
            d = self.get(ESPN_SOCCER.format(lg, "scoreboard"), {"dates": day.replace("-", "")})
            out = []
            for e in d.get("events", []):
                comp = (e.get("competitions") or [{}])[0]
                side = {c.get("homeAway"): c for c in comp.get("competitors", [])}
                if "home" in side and "away" in side:
                    st = (comp.get("status") or e.get("status") or {}).get("type") or {}
                    out.append({"id": e.get("id"), "utc": e.get("date", ""),
                                "home": side["home"]["team"]["displayName"],
                                "away": side["away"]["team"]["displayName"],
                                "home_id": side["home"]["team"]["id"],
                                "away_id": side["away"]["team"]["id"],
                                # матч в двух встречах (плей-офф): 1 / 2, иначе None
                                "leg": (comp.get("leg") or {}).get("value"),
                                "final": bool(st.get("completed")),
                                "hs": side["home"].get("score"), "as": side["away"].get("score")})
            return out
        try:
            return self._cached(f"day_{lg}_{day}.json", DAY_TTL, fetch) or []
        except Exception:
            return []

    # ------------------------------------------------------------ поиск матча
    def find(self, home: str, away: str, kickoff: str) -> Optional[dict]:
        from ..coupon import team_score
        try:
            ko = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
        except ValueError:
            return None
        best, best_s = None, 0.0
        for lg in self.leagues:
            for e in self._day(lg, ko.date().isoformat()):
                try:
                    t = datetime.fromisoformat(e["utc"].replace("Z", "+00:00"))
                except ValueError:
                    continue
                if abs((t - ko).total_seconds()) > 3 * 3600:
                    continue
                s = min(team_score(home, e["home"]), team_score(away, e["away"]))
                if s > best_s:
                    best, best_s = {**e, "league": lg}, s
        return best if best_s >= 0.6 else None

    # ------------------------------------------------------------ основа
    def regulars(self, lg: str, team_id: str, last5: List[dict]) -> List[Regular]:
        """Основа команды по её последним матчам (из lastFiveGames текущего матча)."""
        mine = next((t for t in last5 if str((t.get("team") or {}).get("id")) == str(team_id)), None)
        if not mine:
            return []
        starts: Dict[str, int] = {}
        ga: Dict[str, float] = {}
        n = 0
        for g in (mine.get("events") or [])[-LAST_MATCHES:]:
            gid = g.get("id")
            if not gid:
                continue
            try:
                s = self._summary(g.get("league") or lg, str(gid), final=True)
            except Exception:
                try:   # матч другого турнира (кубок, еврокубок) — ищем по всем лигам
                    s = None
                    for alt in self.leagues:
                        try:
                            s = self._summary(alt, str(gid), final=True)
                            break
                        except Exception:
                            continue
                except Exception:
                    s = None
            if not s:
                continue
            for r in s.get("rosters") or []:
                if str((r.get("team") or {}).get("id")) != str(team_id):
                    continue
                n += 1
                for p in r.get("roster") or []:
                    name = (p.get("athlete") or {}).get("displayName")
                    if not name:
                        continue
                    if p.get("starter"):
                        starts[name] = starts.get(name, 0) + 1
                    st = {x.get("name"): x.get("displayValue") for x in p.get("stats") or []}
                    try:
                        ga[name] = ga.get(name, 0.0) + float(st.get("totalGoals") or 0) \
                            + float(st.get("goalAssists") or 0)
                    except ValueError:
                        pass
        if n < MIN_STARTS:
            return []
        names = sorted((x for x in starts if starts[x] >= MIN_STARTS), key=lambda x: -starts[x])[:REGULARS]
        raw = {x: max(ga.get(x, 0.0), 0.0) for x in names}
        tot = sum(raw.values())
        shares = {x: (raw[x] / tot if tot else 1 / max(len(names), 1)) for x in names}
        shares = {x: max(v, MIN_SHARE) for x, v in shares.items()}
        norm = sum(shares.values()) or 1.0
        return [Regular(x, starts[x] * 90, shares[x] / norm) for x in names]

    # ------------------------------------------------------------ составы
    def lineup(self, home: str, away: str, kickoff: str) -> Optional[Dict[str, SideLineup]]:
        """Только стартовые составы ESPN (без основы); None — ещё нет."""
        e = self.find(home, away, kickoff)
        if e is None:
            return None
        s = self._summary(e["league"], str(e["id"]), final=False)
        out = {}
        for r in (s or {}).get("rosters") or []:
            tid = str((r.get("team") or {}).get("id"))
            side = "home" if tid == str(e["home_id"]) else "away" if tid == str(e["away_id"]) else None
            xi = [(p.get("athlete") or {}).get("displayName") for p in r.get("roster") or []
                  if p.get("starter")]
            if side and len(xi) >= 11:
                out[side] = SideLineup((r.get("team") or {}).get("displayName", ""), xi)
        return out if len(out) == 2 else None

    def for_match(self, home: str, away: str, kickoff: str) -> Optional[Dict[str, SideLineup]]:
        """Подтверждённые составы с отметкой, кто из основы не в старте; None — ещё нет."""
        e = self.find(home, away, kickoff)
        if e is None:
            return None
        s = self._summary(e["league"], str(e["id"]), final=False)
        if not s:
            return None
        out = {}
        for r in s.get("rosters") or []:
            tid = str((r.get("team") or {}).get("id"))
            side = "home" if tid == str(e["home_id"]) else "away" if tid == str(e["away_id"]) else None
            xi = [(p.get("athlete") or {}).get("displayName") for p in r.get("roster") or []
                  if p.get("starter")]
            if side and len(xi) >= 11:
                out[side] = SideLineup((r.get("team") or {}).get("displayName", ""), xi)
        if len(out) != 2:
            # составов нет — не держим «пустой» разбор в кэше дольше EMPTY_TTL
            return None
        for side in ("home", "away"):
            regs = self.regulars(e["league"], e[f"{side}_id"], s.get("last5") or [])
            if regs:
                out[side].known = True
                out[side].missing = compare(out[side].xi, regs)
        return out

    def regulars_for(self, home: str, away: str, kickoff: str) -> Dict[str, List[Regular]]:
        """Только основа (без составов) — дополнить составы API-Football вне топ-5."""
        e = self.find(home, away, kickoff)
        if e is None:
            return {}
        s = self._summary(e["league"], str(e["id"]), final=False) or {}
        return {side: self.regulars(e["league"], e[f"{side}_id"], s.get("last5") or [])
                for side in ("home", "away")}
