"""Свой Elo для клубов вне Европы (Бразилия, Аргентина, MLS, Мексика, Япония,
Китай) — ClubElo их не считает, а Opta запрещает автоматическое использование.

Считается по бесплатной истории football-data.co.uk (/new/*.csv, с 2012):
  * старт 1500, новичок лиги — среднее лиги минус NEWCOMER;
  * после матча R += K·G·(результат − ожидание), G — множитель за разницу
    голов (как в World Football Elo: 1, 1.5, (11+разница)/8);
  * перерыв между сезонами > 45 дней — откат к среднему лиги на REGRESS;
  * преимущество хозяев HFA — своё у лиги (в MLS и Мексике оно велико).
Шансы 1X2 — clubelo.probs_1x2 (Elo → разделение тотала голов, как у ClubElo).

K и HFA подбираются на старых сезонах лиги, проверка — на последних двух
(log-loss 1X2 против нашей модели и закрывающей линии Pinnacle): `footy elo`.
В разборе это второе мнение «Elo» (как ClubElo для Европы); его вес в оценке
footy подбирается по журналу (weights.py).
"""

from __future__ import annotations

import csv
import json
import math
import os
from datetime import datetime
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

from .data import history

LEAGUES = ("BRA", "ARG", "USA", "MEX", "JPN", "CHN")
K_GRID = (15.0, 20.0, 30.0, 40.0)
HFA_GRID = (40.0, 65.0, 90.0, 115.0)
DEFAULT = (20.0, 65.0)
NEWCOMER = 50.0
REGRESS = 0.2
GAP_DAYS = 45
PATH = os.path.join(history.DEFAULT_DIR, "own_elo.json")


def _date(s: str) -> Optional[str]:
    for f in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, f).date().isoformat()
        except ValueError:
            pass
    return None


def load(csv_code: str, directory: str = history.DEFAULT_DIR) -> List[dict]:
    out = []
    for p in history.local_files(csv_code, directory):
        with open(p, encoding="utf-8-sig", errors="ignore") as f:
            for r in csv.DictReader(f):
                d = _date(r.get("Date", ""))
                try:
                    hg, ag = int(r["FTHG"]), int(r["FTAG"])
                except (KeyError, ValueError, TypeError):
                    continue
                if not d:
                    continue
                close = None
                try:
                    xs = [float(r[c]) for c in ("PSCH", "PSCD", "PSCA")]
                    s = sum(1 / x for x in xs)
                    close = [(1 / x) / s for x in xs]
                except (KeyError, ValueError, TypeError, ZeroDivisionError):
                    pass
                out.append({"date": d, "home": r["HomeTeam"].strip(), "away": r["AwayTeam"].strip(),
                            "hg": hg, "ag": ag, "close": close})
    out.sort(key=lambda m: m["date"])
    return out


def expected(rh: float, ra: float, hfa: float) -> float:
    return 1 / (1 + 10 ** (-(rh + hfa - ra) / 400))


def _g(gd: int) -> float:
    gd = abs(gd)
    return 1.0 if gd <= 1 else 1.5 if gd == 2 else (11 + gd) / 8


class Elo:
    def __init__(self, k: float = DEFAULT[0], hfa: float = DEFAULT[1]):
        self.k, self.hfa = k, hfa
        self.r: Dict[str, float] = {}
        self.last: Optional[str] = None
        self.goals: List[float] = []

    def mean(self) -> float:
        return sum(self.r.values()) / len(self.r) if self.r else 1500.0

    def rating(self, team: str) -> float:
        if team not in self.r:
            self.r[team] = (self.mean() - NEWCOMER) if self.r else 1500.0
        return self.r[team]

    def total(self) -> float:
        """Средний тотал лиги за последние ~300 матчей (для разделения голов)."""
        g = self.goals[-300:]
        return sum(g) / len(g) if g else 2.6

    def update(self, m: dict) -> None:
        if self.last and (datetime.fromisoformat(m["date"]) -
                          datetime.fromisoformat(self.last)).days > GAP_DAYS:
            mu = self.mean()
            self.r = {t: mu + (1 - REGRESS) * (v - mu) for t, v in self.r.items()}
        rh, ra = self.rating(m["home"]), self.rating(m["away"])
        w = 1.0 if m["hg"] > m["ag"] else 0.5 if m["hg"] == m["ag"] else 0.0
        d = self.k * _g(m["hg"] - m["ag"]) * (w - expected(rh, ra, self.hfa))
        self.r[m["home"]], self.r[m["away"]] = rh + d, ra - d
        self.last = m["date"]
        self.goals.append(m["hg"] + m["ag"])


@lru_cache(maxsize=4096)
def _probs(we: float, total: float) -> Tuple[float, float, float]:
    """Шансы 1X2 по ожиданию Elo (кэш по округлённым we/тоталу — быстро)."""
    from .data import clubelo
    # probs_1x2 считает ожидание сам: подставляем рейтинги с нужным we и hfa=0
    diff = -400 * math.log10(1 / we - 1)
    p = clubelo.probs_1x2(1500 + diff, 1500, total, hfa=0.0)
    return p["home"], p["draw"], p["away"]


def probs(e: Elo, home: str, away: str, total: Optional[float] = None) -> Dict[str, float]:
    we = expected(e.rating(home), e.rating(away), e.hfa)
    h, d, a = _probs(round(min(max(we, 0.02), 0.98), 3), round(total or e.total(), 1))
    return {"home": h, "draw": d, "away": a}


def walk(ms: List[dict], k: float, hfa: float, start: Optional[str] = None,
         warmup: int = 200) -> Tuple[float, float, int]:
    """Прогон по истории: (log-loss Elo, log-loss закрытия, n) на матчах с даты start."""
    e = Elo(k, hfa)
    ll = llc = 0.0
    n = 0
    for i, m in enumerate(ms):
        if i >= warmup and (start is None or m["date"] >= start) and m["close"]:
            p = probs(e, m["home"], m["away"])
            o = "home" if m["hg"] > m["ag"] else "draw" if m["hg"] == m["ag"] else "away"
            ll -= math.log(max(p[o], 1e-9))
            llc -= math.log(max(m["close"][("home", "draw", "away").index(o)], 1e-9))
            n += 1
        e.update(m)
    return (ll / n if n else float("inf")), (llc / n if n else float("inf")), n


def tune_league(csv_code: str, directory: str = history.DEFAULT_DIR) -> Optional[dict]:
    ms = load(csv_code, directory)
    if len(ms) < 1000:
        return None
    # проверка — матчи последних двух лет; подбор — всё, что раньше
    cut = (datetime.fromisoformat(ms[-1]["date"]).replace(year=int(ms[-1]["date"][:4]) - 2)
           ).date().isoformat()
    old = [m for m in ms if m["date"] < cut]
    best, best_ll = DEFAULT, float("inf")
    for k in K_GRID:
        for h in HFA_GRID:
            ll, _, _ = walk(old, k, h)
            if ll < best_ll:
                best, best_ll = (k, h), ll
    hold, close, n = walk(ms, *best, start=cut)
    hold_d, _, _ = walk(ms, *DEFAULT, start=cut)
    if hold > hold_d:          # на новых матчах подобранное хуже — общие настройки
        best, hold = DEFAULT, hold_d
    return {"csv": csv_code, "k": best[0], "hfa": best[1], "n": n,
            "holdout_ll": round(hold, 5), "default_ll": round(hold_d, 5),
            "closing_ll": round(close, 5), "matches": len(ms)}


def tune_all(directory: str = history.DEFAULT_DIR, path: str = PATH) -> Dict[str, dict]:
    out = {}
    for c in LEAGUES:
        try:
            history.download(c, history.recent_seasons(15), directory)
        except Exception as e:
            print(f"{c}: история не скачалась ({e})")
        r = tune_league(c, directory)
        if r:
            out[c] = r
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    _params.cache_clear()
    return out


@lru_cache(maxsize=1)
def _params(path: str = PATH) -> Dict[str, dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


@lru_cache(maxsize=16)
def league_elo(csv_code: str, day: str, directory: str = history.DEFAULT_DIR) -> Optional[Elo]:
    """Рейтинги лиги на сегодня (кэш на день)."""
    ms = load(csv_code, directory)
    if not ms:
        return None
    p = _params().get(csv_code) or {}
    e = Elo(p.get("k", DEFAULT[0]), p.get("hfa", DEFAULT[1]))
    for m in ms:
        e.update(m)
    return e


def elo_1x2(csv_code: str, home: str, away: str, total: float,
            directory: str = history.DEFAULT_DIR) -> Optional[dict]:
    """Шансы 1X2 по своему Elo или None (лига не наша / клуб не найден)."""
    from . import teams
    if csv_code not in LEAGUES:
        return None
    e = league_elo(csv_code, datetime.now().date().isoformat(), directory)
    if e is None:
        return None
    h, a = teams.best_match(home, e.r), teams.best_match(away, e.r)
    if not h or not a:
        return None
    p = probs(e, h, a, total)
    return {k: round(v, 4) for k, v in p.items()} | {"elo": [round(e.r[h]), round(e.r[a])],
                                                      "source": "own"}


def render(res: Dict[str, dict]) -> str:
    lines = ["Свой Elo (проверка на последних двух годах; log-loss 1X2, меньше — точнее):"]
    for c, r in res.items():
        lines.append(f"  {c}: K {r['k']:g}, преим. хозяев {r['hfa']:g} — Elo {r['holdout_ll']:.4f} "
                     f"(с общими настройками {r['default_ll']:.4f}), закрытие Pinnacle "
                     f"{r['closing_ll']:.4f}; {r['n']} матчей")
    return "\n".join(lines)
