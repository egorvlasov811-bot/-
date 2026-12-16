"""Модель NBA: рейтинги атаки/обороны по очкам -> фора, победа, тотал.

  * очки хозяев = μ + дом + атака_х + оборона_г, очки гостей = μ + атака_г +
    оборона_х; взвешенный МНК с затуханием по времени и «псевдо-матчами»
    (тянут к среднему при малой выборке);
  * разница очков ~ Normal(μ_разн, σ), тотал ~ Normal(μ_тот, σ_т): σ — по
    остаткам. Ничьих нет (овертайм), поэтому P(победа) = Φ(разница / σ);
  * back-to-back (ТЗ): команда, игравшая вчера, — фиксированная поправка:
    свои очки −2.25, очки соперника −0.75 → тотал матча −3, фора −1.5;
  * rest advantage (ТЗ): соперник играл вчера, а команда отдыхала 3+ дня —
    +2 очка отдохнувшей (сервис применяет, см. basketball_service).

Ориентиры для проверки: Elo в стиле FiveThirtyEight и закрывающая линия
ESPN BET / DraftKings. Итог (README): модель намного лучше Elo, но хуже линии,
ставки против линии в минусе — в бот не добавлена.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

B2B_OWN = 2.25   # свои очки команды после вчерашней игры
B2B_OPP = 0.75   # соперник тоже тускнеет: итого тотал −3, фора −1.5
REST_ADV_DAYS = 3    # столько дней отдыха для фактора «rest advantage»
REST_ADV_PTS = 2.0   # очка отдохнувшей команде против вчерашней
DENSITY_NIGHTS = 4   # окно ночей для плотности календаря
DENSITY_GAMES = 3    # столько матчей в окне — плотный календарь
DENSITY_PENALTY = 0.05   # тотал команды −5% при плотном календаре


@dataclass
class NbaParams:
    half_life_days: float = 60.0    # walk-forward 2024/25: 60 дн. лучше 30–240
    prior_games: float = 2.0
    iters: int = 25
    min_sigma: float = 10.0


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def rest_flags(games: Sequence) -> Dict[int, Tuple[bool, bool]]:
    """{id матча: (хозяева играли накануне, гости играли накануне)}."""
    last: Dict[str, date] = {}
    out = {}
    for g in sorted(games, key=lambda g: g.start):
        d = _d(g.start) if len(g.start) >= 10 else _d(g.date)
        # дата старта по UTC: вечерние матчи США переходят на следующий день —
        # «накануне» = разница ровно 1 календарный день по UTC
        out[g.id] = (last.get(g.home) == d - timedelta(days=1),
                     last.get(g.away) == d - timedelta(days=1))
        last[g.home] = d
        last[g.away] = d
    return out


def rest_info(games: Sequence) -> Dict[int, Tuple[bool, bool, int, int]]:
    """{id: (b2b хозяев, b2b гостей, дней отдыха хозяев, гостей)}.
    Отдых = календарных дней с прошлой игры команды (0 — играли вчера,
    999 — в выборке ещё не играла)."""
    last: Dict[str, date] = {}
    out = {}
    for g in sorted(games, key=lambda g: g.start):
        d = _d(g.start) if len(g.start) >= 10 else _d(g.date)
        dh = (d - last[g.home]).days if g.home in last else 999
        da = (d - last[g.away]).days if g.away in last else 999
        out[g.id] = (last.get(g.home) == d - timedelta(days=1),
                     last.get(g.away) == d - timedelta(days=1), dh, da)
        last[g.home] = d
        last[g.away] = d
    return out


def schedule_density(games: Sequence) -> Dict[str, set]:
    """Плотность календаря (ТЗ): {команда: даты}, где матч команды —
    третий (или более) за DENSITY_NIGHTS ночей, включая эту игру."""
    per: Dict[str, List[date]] = {}
    for g in games:
        d = _d(g.start) if len(g.start) >= 10 else _d(g.date)
        per.setdefault(g.home, []).append(d)
        per.setdefault(g.away, []).append(d)
    out: Dict[str, set] = {}
    for team, ds in per.items():
        days = sorted(set(ds))
        dense = set()
        for d in days:
            n = sum(1 for x in days if d - timedelta(days=DENSITY_NIGHTS - 1) <= x <= d)
            if n >= DENSITY_GAMES:
                dense.add(d)
        if dense:
            out[team] = dense
    return out


class NbaModel:
    def __init__(self, games: Sequence, ref_date: str, params: Optional[NbaParams] = None,
                 rest: Optional[Dict[int, Tuple[bool, bool]]] = None):
        p = self.p = params or NbaParams()
        ref = _d(ref_date)
        past = [g for g in games if g.date < ref_date and g.hs is not None]
        self.rest = rest if rest is not None else rest_flags(games)
        rows = []
        for g in past:
            age = (ref - _d(g.date)).days
            w = 0.5 ** (age / p.half_life_days)
            if w < 0.01:
                continue
            bh, ba = self.rest.get(g.id, (False, False))
            rows.append((g.home, g.away, g.hs, g.as_, w, bh, ba))
        teams = sorted({r[0] for r in rows} | {r[1] for r in rows})
        att = {t: 0.0 for t in teams}
        dfn = {t: 0.0 for t in teams}
        sw = sum(r[4] for r in rows) or 1.0
        mu = sum(r[4] * (r[2] + r[3]) / 2 for r in rows) / sw if rows else 112.0
        hca = 2.5
        for _ in range(p.iters if rows else 0):
            # b2b не фитируем — фиксированная поправка ТЗ применяется в _pts
            num = sum(r[4] * ((r[2] - hca - att[r[0]] - dfn[r[1]]) +
                              (r[3] - att[r[1]] - dfn[r[0]])) for r in rows)
            mu = num / (2 * sw)
            hca = sum(r[4] * (r[2] - mu - att[r[0]] - dfn[r[1]]) for r in rows) / sw
            na = {t: 0.0 for t in teams}
            wa = {t: p.prior_games for t in teams}
            nd = {t: 0.0 for t in teams}
            for h, a, hs, as_, w, bh, ba in rows:
                na[h] += w * (hs - mu - hca - dfn[a])
                na[a] += w * (as_ - mu - dfn[h])
                wa[h] += w
                wa[a] += w
            att = {t: na[t] / wa[t] for t in teams}
            for h, a, hs, as_, w, bh, ba in rows:
                nd[a] += w * (hs - mu - hca - att[h])
                nd[h] += w * (as_ - mu - att[a])
            dfn = {t: nd[t] / wa[t] for t in teams}
        self.mu, self.hca, self.att, self.dfn = mu, hca, att, dfn
        self.b2b = B2B_OWN           # для совместимости: размер поправки на свои очки
        # σ разницы и тотала — по взвешенным остаткам
        rm = rt = 0.0
        for h, a, hs, as_, w, bh, ba in rows:
            eh, ea = self._pts(h, a, bh, ba)
            rm += w * ((hs - as_) - (eh - ea)) ** 2
            rt += w * ((hs + as_) - (eh + ea)) ** 2
        self.sigma = max(p.min_sigma, math.sqrt(rm / sw)) if rows else 12.5
        self.sigma_t = max(p.min_sigma, math.sqrt(rt / sw)) if rows else 19.0

    def _pts(self, home: str, away: str, bh: bool = False, ba: bool = False) -> Tuple[float, float]:
        # b2b (ТЗ): свои очки −2.25, сопернику −0.75 → тотал матча −3, фора −1.5
        eh = self.mu + self.hca + self.att.get(home, 0.0) + self.dfn.get(away, 0.0) \
            - (B2B_OWN if bh else 0.0) - (B2B_OPP if ba else 0.0)
        ea = self.mu + self.att.get(away, 0.0) + self.dfn.get(home, 0.0) \
            - (B2B_OWN if ba else 0.0) - (B2B_OPP if bh else 0.0)
        return eh, ea

    def predict(self, home: str, away: str, b2b_home: bool = False,
                b2b_away: bool = False) -> Dict[str, float]:
        eh, ea = self._pts(home, away, b2b_home, b2b_away)
        m, t = eh - ea, eh + ea
        return {"pts_home": eh, "pts_away": ea, "margin": m, "total": t,
                "p_home": _phi(m / self.sigma), "sigma": self.sigma, "sigma_t": self.sigma_t}

    def p_cover(self, pred: dict, spread: float) -> float:
        """P(хозяева покрывают фору spread), spread < 0 — хозяева дают очки."""
        return _phi((pred["margin"] + spread) / pred["sigma"])

    def p_over(self, pred: dict, line: float) -> float:
        return 1 - _phi((line - pred["total"]) / pred["sigma_t"])

    def p_team_over(self, pred: dict, line: float, side: str) -> float:
        """P(инд. тотал команды больше line): очки ~ N((тотал ± разница)/2, ...).
        Разница и тотал независимы: σ_команды = √(σ² + σ_t²) / 2."""
        mean = (pred["total"] + pred["margin"]) / 2 if side == "home" \
            else (pred["total"] - pred["margin"]) / 2
        sd = math.hypot(pred["sigma"], pred["sigma_t"]) / 2
        return 1 - _phi((line - mean) / sd)


# ------------------------------------------------------------------ составы
class Availability:
    """Поправка на состав: кто из сильных игроков пропускает или вернулся.

    Вклад игрока v — средний Game Score за сыгранный матч (затухание по его
    матчам, сжатие к 0 при малой выборке). Доступность a — доля последних матчей
    команды, где он играл (EMA по матчам команды). Для матча:
        x(команда) = Σ v · (сыграл сейчас − a)
    Рейтинги команд уже отражают «обычный» состав, поэтому важен только
    сдвиг относительно него: пропуск звезды — минус, возвращение — плюс.
    Матчи обрабатываются строго по порядку: update() — после прогноза.
    """

    def __init__(self, decay: float = 0.9, team_alpha: float = 1 / 15, shrink: float = 3.0):
        self.decay, self.alpha, self.shrink = decay, team_alpha, shrink
        self.sum: Dict[str, float] = {}
        self.wt: Dict[str, float] = {}
        self.avail: Dict[str, Dict[str, float]] = {}   # команда -> игрок -> доступность

    def value(self, pid: str) -> float:
        return self.sum.get(pid, 0.0) / (self.wt.get(pid, 0.0) + self.shrink)

    def x(self, team: str, played: Sequence[str]) -> float:
        av = self.avail.get(team, {})
        ps = set(played)
        return sum(self.value(p) * ((p in ps) - av.get(p, 0.0)) for p in ps | set(av))

    def update(self, team: str, rows: Sequence) -> None:
        av = self.avail.setdefault(team, {})
        played = {r.pid for r in rows if r.played}
        for p in set(av) | played:
            av[p] = (1 - self.alpha) * av.get(p, 0.0) + self.alpha * (p in played)
        for p in [p for p, a in av.items() if a < 0.02 and p not in played]:
            del av[p]
        for r in rows:
            if r.played:
                self.sum[r.pid] = self.decay * self.sum.get(r.pid, 0.0) + r.gmsc
                self.wt[r.pid] = self.decay * self.wt.get(r.pid, 0.0) + 1


# ------------------------------------------------------------------ Elo (538)
class Elo:
    """Elo в стиле FiveThirtyEight: K=20, дом +100, множитель за разницу очков,
    между сезонами — 25% возврата к 1505."""

    def __init__(self, k: float = 20.0, home: float = 100.0, carry: float = 0.75):
        self.k, self.home, self.carry = k, home, carry
        self.r: Dict[str, float] = {}
        self.season: Optional[int] = None

    @staticmethod
    def season_of(g) -> int:
        d = _d(g.date)
        return d.year if d.month >= 8 else d.year - 1

    def p_home(self, home: str, away: str) -> float:
        dr = self.r.get(home, 1505) + self.home - self.r.get(away, 1505)
        return 1 / (1 + 10 ** (-dr / 400))

    def update(self, g) -> None:
        s = self.season_of(g)
        if self.season is not None and s != self.season:
            self.r = {t: 1505 + self.carry * (v - 1505) for t, v in self.r.items()}
        self.season = s
        rh, ra = self.r.get(g.home, 1505), self.r.get(g.away, 1505)
        p = self.p_home(g.home, g.away)
        y = 1.0 if g.hs > g.as_ else 0.0
        mov = abs(g.hs - g.as_)
        diff = (rh + self.home - ra) if y else (ra - rh - self.home)
        mult = ((mov + 3) ** 0.8) / (7.5 + 0.006 * diff)
        delta = self.k * mult * (y - p)
        self.r[g.home] = rh + delta
        self.r[g.away] = ra - delta


# ------------------------------------------------------------------ проверка
def no_vig(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if not a or not b:
        return None
    ia, ib = 1 / a, 1 / b
    return ia / (ia + ib)


def walk_forward(games: Sequence, start: str, params: NbaParams, lines: Dict[int, object],
                 end: str = "9999", refit_days: int = 7, edge_pts: float = 3.0,
                 box: Optional[Dict[int, dict]] = None, beta: float = 0.0,
                 gamma: float = 0.0, pairs: Optional[list] = None) -> dict:
    """Log-loss победы: доля хозяев, Elo, модель, линия; ставки против форы/тотала.

    ATS: если модель расходится с форой DK на ≥ edge_pts очков — ставка на
    сторону модели по −110 (1.91); безубыточность 52.4%.
    """
    rest = rest_flags(games)
    elo = Elo()
    av = Availability() if box is not None else None
    model, fitted = None, None
    ll = {"home": [], "elo": [], "model": [], "line": [], "blend": []}
    ats, ou = [], []
    mae_m = mae_l = 0.0
    n_l = 0
    home_rate = None
    for g in sorted(games, key=lambda g: g.start):
        if g.date >= start and g.date < end:
            if fitted is None or (_d(g.date) - _d(fitted)).days >= refit_days:
                model = NbaModel(games, g.date, params, rest)
                fitted = g.date
                past = [x for x in games if x.date < g.date]
                home_rate = sum(x.hs > x.as_ for x in past) / len(past) if past else 0.58
            bh, ba = rest.get(g.id, (False, False))
            pr = model.predict(g.home, g.away, bh, ba)
            bx = (box or {}).get(g.id)
            if av is not None and bx and g.home in bx and g.away in bx:
                xh = av.x(g.home, [r.pid for r in bx[g.home] if r.played])
                xa = av.x(g.away, [r.pid for r in bx[g.away] if r.played])
                if pairs is not None:
                    pairs.append((g.date, (g.hs - g.as_) - pr["margin"],
                                  (g.hs + g.as_) - pr["total"], xh - xa, xh + xa))
                pr["margin"] += beta * (xh - xa)
                pr["total"] += gamma * (xh + xa)
                pr["p_home"] = _phi(pr["margin"] / pr["sigma"])
            y = g.hs > g.as_
            pe = elo.p_home(g.home, g.away)
            ln = lines.get(g.id)
            pl = no_vig(ln.ml_home, ln.ml_away) if ln else None
            cands = {"home": home_rate, "elo": pe, "model": pr["p_home"]}
            if pl is not None:
                cands["line"] = pl
                cands["blend"] = 0.5 * pl + 0.5 * pr["p_home"]
            for k, p in cands.items():
                p = min(max(p, 1e-6), 1 - 1e-6)
                ll[k].append(-math.log(p if y else 1 - p))
            if ln and ln.spread is not None:
                margin = g.hs - g.as_
                mae_m += abs(margin - pr["margin"])
                mae_l += abs(margin + ln.spread)
                n_l += 1
                gap = pr["margin"] + ln.spread      # > 0: модель за хозяев против форы
                if abs(gap) >= edge_pts and margin + ln.spread != 0:
                    won = (margin + ln.spread > 0) == (gap > 0)
                    ats.append(0.91 if won else -1.0)
            if ln and ln.total is not None:
                gap = pr["total"] - ln.total
                tot = g.hs + g.as_
                if abs(gap) >= edge_pts and tot != ln.total:
                    won = (tot > ln.total) == (gap > 0)
                    ou.append(0.91 if won else -1.0)
        elo.update(g)
        if av is not None:
            bx = (box or {}).get(g.id) or {}
            for t in (g.home, g.away):
                if t in bx:
                    av.update(t, bx[t])

    def avg(xs):
        return sum(xs) / len(xs) if xs else None
    return {"n": len(ll["model"]),
            "logloss": {k: avg(v) for k, v in ll.items()},
            "n_line": len(ll["line"]),
            "mae_model": mae_m / n_l if n_l else None,
            "mae_line": mae_l / n_l if n_l else None,
            "ats_n": len(ats), "ats_roi": avg(ats),
            "ats_hit": (sum(1 for x in ats if x > 0) / len(ats)) if ats else None,
            "ou_n": len(ou), "ou_roi": avg(ou),
            "ou_hit": (sum(1 for x in ou if x > 0) / len(ou)) if ou else None}
