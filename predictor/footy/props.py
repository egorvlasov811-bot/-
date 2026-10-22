"""Угловые и карточки: модель по истории лиги + честная линия Pinnacle.

Модель — те же мультипликативные рейтинги, что и для голов (ratings.fit_ratings),
но по угловым (HC/AC) и карточкам (жёлтые+красные) из CSV football-data.co.uk;
распределение суммы — отрицательное биномиальное (угловые «разбросаннее»
Пуассона), дисперсия — по остаткам за последний год.

Walk-forward 2023–2026, 8 лиг, 8754 матча (log-loss ТБ/ТМ, ср. по 3 линиям):
  угловые 8.5–10.5:   модель 0.6715 vs среднее лиги 0.6711 — команды почти
                      ничего не добавляют, угловые в основном случайны;
  карточки 3.5–5.5:   модель 0.6171 vs 0.6233 — небольшой плюс.
Судья (только АПЛ) и «равность» матча по линии — на истории хуже, не берём.
Поэтому итог — линия Pinnacle (если есть), модель — второе мнение; перевес
ищем ценой: кэф мягкой конторы (Пари Матч и т.п.) выше «брать не ниже».
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from . import ratings as rt
from . import teams as tm
from .data import history

HALF_LIFE = 365.0
PRIOR_GAMES = 30.0
WINDOW_DAYS = 3 * 365
KINDS = {"corners": (("HC", "AC"), ()), "cards": (("HY", "AY"), ("HR", "AR"))}
LINES = {"corners": (7.5, 8.5, 9.5, 10.5, 11.5), "cards": (2.5, 3.5, 4.5, 5.5, 6.5)}


@dataclass
class Row:
    date: str
    home: str
    away: str
    hg: float      # для fit_ratings: счётчик хозяев (угловые/карточки)
    ag: float


def _date(s: str) -> Optional[str]:
    for f in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, f).date().isoformat()
        except ValueError:
            pass
    return None


def load_counts(paths: List[str], kind: str) -> List[Row]:
    (h, a), extra = KINDS[kind]
    out = []
    for p in paths:
        with open(p, encoding="utf-8-sig", errors="ignore") as f:
            for r in csv.DictReader(f):
                try:
                    hv = int(r[h]) + sum(int(r[x]) for x in extra[:1])
                    av = int(r[a]) + sum(int(r[x]) for x in extra[1:])
                except (KeyError, ValueError, TypeError):
                    continue
                d = _date(r.get("Date", ""))
                if d:
                    out.append(Row(d, r["HomeTeam"], r["AwayTeam"], hv, av))
    out.sort(key=lambda x: x.date)
    return out


# ------------------------------------------------------------------ распределение
def nb_pmf(k: int, mu: float, disp: float) -> float:
    """Отриц. биномиальное с Var = mu + mu²/disp (disp → ∞ — Пуассон)."""
    mu = max(mu, 1e-6)
    if disp > 1e4:
        return math.exp(-mu + k * math.log(mu) - math.lgamma(k + 1))
    p = disp / (disp + mu)
    return math.exp(math.lgamma(k + disp) - math.lgamma(disp) - math.lgamma(k + 1)
                    + disp * math.log(p) + k * math.log(1 - p))


def total_dist(mh: float, ma: float, disp: float, kmax: int = 40) -> List[float]:
    ph = [nb_pmf(k, mh, disp) for k in range(kmax)]
    pa = [nb_pmf(k, ma, disp) for k in range(kmax)]
    tot = [0.0] * (2 * kmax)
    for i, x in enumerate(ph):
        for j, y in enumerate(pa):
            tot[i + j] += x * y
    return tot


def p_over(dist: List[float], line: float) -> float:
    """P(сумма > line); на целой линии возврат не считаем (только .5 линии)."""
    return sum(v for k, v in enumerate(dist) if k > line)


# ------------------------------------------------------------------ модель
@dataclass
class CountModel:
    kind: str
    book: rt.RatingBook
    disp: float
    league_mean: Tuple[float, float]

    def expected(self, home: str, away: str) -> Tuple[float, float, bool]:
        """(хозяева, гости, обе команды известны)."""
        h = tm.best_match(home, self.book.teams)
        a = tm.best_match(away, self.book.teams)
        mh, ma = self.book.expected_goals(h or home, a or away)
        return mh, ma, bool(h and a)

    def probs(self, home: str, away: str) -> dict:
        mh, ma, known = self.expected(home, away)
        dist = total_dist(mh, ma, self.disp)
        return {"home": round(mh, 2), "away": round(ma, 2), "known": known,
                "over": {f"{ln:g}": round(p_over(dist, ln), 4) for ln in LINES[self.kind]}}


def fit(rows: List[Row], kind: str, ref: Optional[str] = None) -> Optional[CountModel]:
    if not rows:
        return None
    ref = ref or date.today().isoformat()
    d0 = date.fromisoformat(ref)
    rows = [r for r in rows if 0 <= (d0 - date.fromisoformat(r.date)).days < WINDOW_DAYS]
    if len(rows) < 100:
        return None
    book = rt.fit_ratings(rows, ref_date=ref, half_life_days=HALF_LIFE,
                          prior_games=PRIOR_GAMES, home_adv_bounds=(0.5, 2.0))
    year = [r for r in rows if (d0 - date.fromisoformat(r.date)).days < 365] or rows
    num = den = 0.0
    for r in year:
        eh, ea = book.expected_goals(r.home, r.away)
        for y, e in ((r.hg, eh), (r.ag, ea)):
            num += (y - e) ** 2 - e
            den += e * e
    disp = max(2.0, den / num) if num > 0 else 1e6
    mean = (sum(r.hg for r in year) / len(year), sum(r.ag for r in year) / len(year))
    return CountModel(kind, book, disp, mean)


def league_model(code: str, kind: str, directory: str = history.DEFAULT_DIR,
                 ref: Optional[str] = None) -> Optional[CountModel]:
    files = history.local_files(code, directory)
    return fit(load_counts(files, kind), kind, ref) if files else None


# ------------------------------------------------------------------ линия
def fair_lines(fair: Dict[str, dict]) -> Dict[str, float]:
    """{'9.5': {'over': 2.05, 'under': 1.78}} -> {'9.5': P(больше)} без маржи."""
    out = {}
    for ln, sides in (fair or {}).items():
        o, u = sides.get("over"), sides.get("under")
        if o and u:
            out[f"{float(ln):g}"] = (1 / o) / (1 / o + 1 / u)
    return out


def main_line(fair_over: Dict[str, float]) -> Optional[str]:
    """Основная линия — где шансы ближе всего к 50/50 (только .5 линии)."""
    half = {ln: p for ln, p in fair_over.items() if float(ln) % 1 == 0.5}
    if not half:
        return None
    return min(half, key=lambda ln: abs(half[ln] - 0.5))


# ------------------------------------------------------------------ жёлтые (РФ-конторы)
# Pinnacle в «картах», судя по всему, считает и красные, а Пари/Фонбет/Марафон —
# только жёлтые. ЛЧ 20–21.10.2026: линия Pinnacle ждала ~3.8 карт за матч,
# жёлтых было 2.94 (18 матчей), красных в лигах ~0.175 за матч. Поэтому для
# сравнения с кэфами российских контор сдвигаем распределение вниз на
# CARDS_SHIFT карты (смесь P(>L) и P(>L+1)). 0.3 — столько закладывают сами
# российские конторы (их линия ЖК без маржи); 0.5 давало «ТМ — VALUE» почти в
# каждом матче, то есть сдвиг, а не перевес. Уточняется `footy picks cards`.
import os as _os

CARDS_SHIFT = float(_os.environ.get("FOOTY_CARDS_SHIFT", 0.3))


def _over_at(fair_over: Dict[str, float], ln: float) -> Optional[float]:
    p = fair_over.get(f"{ln:g}")
    if p is not None:
        return p
    lo, lo2 = fair_over.get(f"{ln - 1:g}"), fair_over.get(f"{ln - 2:g}")
    if lo is not None and lo2:          # хвост: геометрическое продолжение
        return lo * lo / lo2
    return lo * 0.75 if lo is not None else None


def yellows_only(fair_over: Dict[str, float], shift: Optional[float] = None) -> Dict[str, float]:
    """P(жёлтых > L) из P(карт > L) Pinnacle: (1−w)·P(>L) + w·P(>L+1)."""
    w = CARDS_SHIFT if shift is None else shift
    if w <= 0:
        return dict(fair_over)
    out = {}
    for k, p in fair_over.items():
        ln = float(k)
        nxt = _over_at(fair_over, ln + 1)
        out[k] = p if nxt is None else (1 - w) * p + w * min(p, nxt)
    return out


def implied_mean(fair_over: Dict[str, float]) -> Optional[float]:
    """Среднее число карт, при котором Пуассон даёт P(>main) как в линии."""
    ln = main_line(fair_over)
    if ln is None:
        return None
    target, L = fair_over[ln], float(ln)

    def p_over_pois(mu):
        k_max = int(L)
        cdf = sum(math.exp(-mu) * mu ** k / math.factorial(k) for k in range(k_max + 1))
        return 1 - cdf
    lo, hi = 0.1, 15.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if p_over_pois(mid) < target:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2, 3)
