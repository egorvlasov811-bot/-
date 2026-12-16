"""Модель NHL: рейтинги по голам и броскам -> исход с учётом ОТ, тоталы, фора.

  * сила атаки/обороны — тот же fit_ratings, что в футболе (затухание по
    времени, псевдо-матчи), на голах ОСНОВНОГО времени (гол в ОТ и буллитный
    «гол» убираются — иначе ничья превращается в победу с разницей 1);
  * бросковый рейтинг (броски в створ) — менее шумная оценка силы, аналог xG;
    λ = голы^(1−w) · (броски·реализация)^w;
  * основное время — Пуассон; P(ничья за 60 мин) слегка поправляется к факту;
  * ОТ/буллиты — доля побед хозяев по истории;
  * линия NHL «победа» (moneyline) включает ОТ: P = P(П1 осн.) + P(ничья)·p_ОТ;
  * тотал считается с учётом ОТ: при ничьей в основное время добавляется 1 гол;
  * фора −1.5: победа с разницей ≥ 2 бывает только в основное время.

Параметры по умолчанию — лучшие из walk-forward проверки (см. README).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from . import ratings as rt
from . import teams as tm


@dataclass
class HockeyParams:
    """Подобрано walk-forward на NHL 2024–2026 (~2900 матчей), log-loss победы
    с ОТ: доля хозяев 0.690, Elo 0.682, модель 0.677. Растяжение вероятностей
    (калибровка) на отложенном сезоне не подтвердилось — не применяется."""
    half_life_days: float = 150.0
    prior_games: float = 6.0
    shots_weight: float = 0.5   # 0.5 лучше и голов (0.6816), и одних бросков
    tie_mult: float = 1.4       # Пуассон даёт 16% ничьих за 60 мин, факт — 23%
    ot_home: float = 0.52       # доля побед хозяев в ОТ/буллитах (оценивается)
    max_goals: int = 12
    # пустые ворота: при −1/−2/−3 вратаря меняют на полевого — доля матчей,
    # где ведущий забивает ещё (разница k → k+1). Пуассон этого не знает:
    # без поправки разница «1» у него в 28% матчей, на деле 18%. Подобрано на
    # сезоне 2024/25, проверено на 2025/26: форы осн. времени 76.5%→72.1% стало
    # 72.6%→73.1% (прогноз→факт), тоталы и ИТБ не хуже, победа не меняется
    en_shift: Tuple[float, ...] = (0.385, 0.316, 0.05)


@dataclass
class _G:
    """Матч для fit_ratings (поля date/home/away/hg/ag)."""
    date: str
    home: str
    away: str
    hg: float
    ag: float


def regulation_goals(g) -> Tuple[int, int]:
    """Голы за 60 минут: при ОТ/буллитах у победителя убираем решающий «гол»."""
    hg, ag = g.hg, g.ag
    if g.last_period in ("OT", "SO"):
        if hg > ag:
            hg -= 1
        else:
            ag -= 1
    return hg, ag


def _pois(k: int, lam: float) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


# ------------------------------------------------------------------ спецбригады (ТЗ)
SPECIAL_TEAMS_MIN_PP = 5.0    # разница (PP%+PK%) между командами, п.п.
SPECIAL_TEAMS_PER_PP = 0.015  # гола ожидания за каждый п.п. сверх порога
SPECIAL_TEAMS_CAP = 0.12      # потолок сдвига λ за спецбригады


def special_teams_delta(pp_home: Optional[float], pk_home: Optional[float],
                        pp_away: Optional[float], pk_away: Optional[float]) -> float:
    """Микро-корректировка спецбригад: разница сумм PP%+PK% > 5 п.п. ->
    небольшой бонус λ команде с сильными спецбригадами (форы и тоталы фаворита
    спецбригад честнее). >0 — хозяева сильнее, <0 — гости. Без данных — 0."""
    if None in (pp_home, pk_home, pp_away, pk_away):
        return 0.0
    diff = (pp_home + pk_home) - (pp_away + pk_away)
    excess = abs(diff) - SPECIAL_TEAMS_MIN_PP
    if excess <= 0:
        return 0.0
    return math.copysign(min(SPECIAL_TEAMS_CAP, SPECIAL_TEAMS_PER_PP * excess), diff)


class HockeyModel:
    def __init__(self, games: Sequence, ref_date: str,
                 params: Optional[HockeyParams] = None):
        p = self.p = params or HockeyParams()
        past = [g for g in games if g.date < ref_date and g.hg is not None]
        reg = [_G(g.date, g.home, g.away, *regulation_goals(g)) for g in past]
        self.goals = rt.fit_ratings(reg, ref_date=ref_date,
                                    half_life_days=p.half_life_days,
                                    prior_games=p.prior_games)
        shots = [_G(g.date, g.home, g.away, g.home_sog, g.away_sog) for g in past
                 if g.home_sog is not None and g.away_sog is not None]
        self.shots = rt.fit_ratings(shots, ref_date=ref_date,
                                    half_life_days=p.half_life_days,
                                    prior_games=p.prior_games) if shots else None
        tot_g = sum(a + b for a, b in ((r.hg, r.ag) for r in reg[-2000:]))
        tot_s = sum(s.hg + s.ag for s in shots[-2000:]) if shots else 0
        self.shoot_pct = tot_g / tot_s if tot_s else 0.1

    def _key(self, book, name):
        if name in book.teams:
            return name
        return tm.best_match(name, book.teams) or name

    def lambdas(self, home: str, away: str) -> Tuple[float, float]:
        lh, la = self.goals.expected_goals(self._key(self.goals, home),
                                           self._key(self.goals, away))
        w = self.p.shots_weight
        if self.shots is not None and w > 0:
            # без футбольного ограничения «≤ 6 голов»: бросков за матч ~30
            b = self.shots
            rh, ra = b.rating(self._key(b, home)), b.rating(self._key(b, away))
            sh = b.mu * b.home_adv * rh.attack * ra.defense
            sa = b.mu * ra.attack * rh.defense
            lh = lh ** (1 - w) * (sh * self.shoot_pct) ** w
            la = la ** (1 - w) * (sa * self.shoot_pct) ** w
        return lh, la

    def matrix(self, lh: float, la: float) -> List[List[float]]:
        n = self.p.max_goals
        ph = [_pois(i, lh) for i in range(n + 1)]
        pa = [_pois(j, la) for j in range(n + 1)]
        m = [[ph[i] * pa[j] for j in range(n + 1)] for i in range(n + 1)]
        if self.p.tie_mult != 1.0:
            tie = sum(m[i][i] for i in range(n + 1))
            new_tie = min(0.9, tie * self.p.tie_mult)
            off = 1 - tie
            for i in range(n + 1):
                for j in range(n + 1):
                    m[i][j] *= (new_tie / tie) if i == j else ((1 - new_tie) / off)
        for k, e in enumerate(self.p.en_shift, start=1):
            if e <= 0:
                continue
            for i in range(n):            # последняя строка/столбец — край матрицы
                for j in range(n):
                    if i - j == k:
                        mv = m[i][j] * e
                        m[i][j] -= mv
                        m[i + 1][j] += mv
                    elif j - i == k:
                        mv = m[i][j] * e
                        m[i][j] -= mv
                        m[i][j + 1] += mv
        z = sum(map(sum, m))
        return [[v / z for v in row] for row in m]

    def probs(self, home: str, away: str) -> Dict[str, float]:
        lh, la = self.lambdas(home, away)
        return self._probs_from(lh, la)

    def probs_with_special_teams(self, home: str, away: str,
                                 pp_home: Optional[float], pk_home: Optional[float],
                                 pp_away: Optional[float], pk_away: Optional[float]
                                 ) -> Dict[str, float]:
        """probs() с микро-корректировкой спецбригад (ТЗ): разница (PP%+PK%)
        > 5 п.п. -> небольшой бонус λ команде с сильными спецбригадами.
        Без данных — обычный probs()."""
        lh, la = self.lambdas(home, away)
        d = special_teams_delta(pp_home, pk_home, pp_away, pk_away)
        if d > 0:
            lh += d
        elif d < 0:
            la -= d
        return self._probs_from(lh, la)

    def _probs_from(self, lh: float, la: float) -> Dict[str, float]:
        m = self.matrix(lh, la)
        n = len(m)
        reg_h = sum(m[i][j] for i in range(n) for j in range(n) if i > j)
        tie = sum(m[i][i] for i in range(n))
        reg_a = 1 - reg_h - tie
        ml_h = reg_h + tie * self.p.ot_home
        out = {"lam_home": lh, "lam_away": la, "reg_home": reg_h, "reg_tie": tie,
               "reg_away": reg_a, "ml_home": ml_h, "ml_away": 1 - ml_h,
               "pl_home_m15": sum(m[i][j] for i in range(n) for j in range(n) if i - j >= 2),
               "pl_away_m15": sum(m[i][j] for i in range(n) for j in range(n) if j - i >= 2)}
        out["pl_home_p15"] = 1 - out["pl_away_m15"]
        out["pl_away_p15"] = 1 - out["pl_home_m15"]
        for line in (4.5, 5.5, 6.5, 7.5):
            # итоговый тотал с ОТ: при ничьей за 60 минут — плюс 1 гол
            out[f"over_{line:g}"] = sum(
                m[i][j] for i in range(n) for j in range(n)
                if i + j + (1 if i == j else 0) > line)
        return out


# ------------------------------------------------------------------ проверка
def estimate_ot_home(games: Sequence) -> float:
    ot = [g for g in games if g.last_period in ("OT", "SO") and g.hg is not None]
    return sum(1 for g in ot if g.hg > g.ag) / len(ot) if ot else 0.52


def walk_forward(games: Sequence, start: str, params: HockeyParams,
                 refit_days: int = 7) -> dict:
    """Log-loss/Brier исхода с ОТ (moneyline) и калибровка ничьих за 60 мин."""
    model = None
    fitted = None
    ll = br = 0.0
    n = 0
    tie_pred = tie_act = 0.0
    over_ll = 0.0
    for g in games:
        if g.date < start or g.hg is None:
            continue
        if fitted is None or rt._days_between(fitted, g.date) >= refit_days:
            model = HockeyModel(games, g.date, params)
            fitted = g.date
        pr = model.probs(g.home, g.away)
        p = min(max(pr["ml_home"], 1e-6), 1 - 1e-6)
        y = 1.0 if g.hg > g.ag else 0.0
        ll -= math.log(p if y else 1 - p)
        br += (p - y) ** 2
        rh, ra = regulation_goals(g)
        tie_pred += pr["reg_tie"]
        tie_act += 1.0 if rh == ra else 0.0
        po = min(max(pr["over_5.5"], 1e-6), 1 - 1e-6)
        over_ll -= math.log(po if (g.hg + g.ag) > 5.5 else 1 - po)
        n += 1
    return {"n": n, "logloss": ll / n, "brier": br / n, "tie_pred": tie_pred / n,
            "tie_act": tie_act / n, "over55_logloss": over_ll / n} if n else {"n": 0}


# ------------------------------------------------------- основное время по линии
def fit_to_line(model: "HockeyModel", lh0: float, la0: float, p_ml_home: float,
                total: Optional[Tuple[float, float]] = None) -> Tuple[float, float]:
    """λ хозяев/гостей, при которых модель повторяет линию Pinnacle: победу с ОТ
    и (если есть) вероятность ТБ основной линии (тотал с ОТ). Сила команд —
    из линии, форма распределения (ничьи, ОТ, Пуассон) — из модели."""
    mu0 = lh0 + la0

    def ml_home(lh, la):
        m = model.matrix(lh, la)
        n = len(m)
        reg_h = sum(m[i][j] for i in range(n) for j in range(i))
        tie = sum(m[i][i] for i in range(n))
        return reg_h + tie * model.p.ot_home

    def share_for(mu):          # доля голов хозяев, при которой П1 с ОТ = линии
        lo, hi = 0.05, 0.95
        for _ in range(30):
            s = (lo + hi) / 2
            if ml_home(mu * s, mu * (1 - s)) < p_ml_home:
                lo = s
            else:
                hi = s
        return (lo + hi) / 2

    mu = mu0
    if total is not None:
        line, p_over = total
        lo, hi = 2.0, 12.0
        for _ in range(30):
            mu = (lo + hi) / 2
            s = share_for(mu)
            if over_ratio(model.matrix(mu * s, mu * (1 - s)), line, with_ot=True) < p_over:
                lo = mu
            else:
                hi = mu
        mu = (lo + hi) / 2
    s = share_for(mu)
    return mu * s, mu * (1 - s)


def over_line(m: List[List[float]], line: float, with_ot: bool = False) -> float:
    n = len(m)
    return sum(m[i][j] for i in range(n) for j in range(n)
               if i + j + (1 if with_ot and i == j else 0) > line)


def over_ratio(m: List[List[float]], line: float, with_ot: bool = False) -> float:
    """Шанс ТБ так, как его даёт линия без маржи: для целой линии (6.0) —
    без возврата, P(>L) / (P(>L) + P(<L))."""
    n = len(m)
    w = l = 0.0
    for i in range(n):
        for j in range(n):
            t = i + j + (1 if with_ot and i == j else 0)
            if t > line:
                w += m[i][j]
            elif t < line:
                l += m[i][j]
    return w / (w + l) if w + l else 0.0


def _wl(m, cond) -> Tuple[float, float]:
    """(выигрыш, проигрыш) по условию cond(i, j) -> +1/0/-1 (0 — возврат)."""
    w = l = 0.0
    n = len(m)
    for i in range(n):
        for j in range(n):
            c = cond(i, j)
            if c > 0:
                w += m[i][j]
            elif c < 0:
                l += m[i][j]
    return w, l


def reg_markets(m: List[List[float]], totals=(3.5, 4, 4.5, 5, 5.5, 6, 6.5, 7, 7.5),
                spreads=(-2.5, -2, -1.5, -1, 0, 1, 1.5, 2, 2.5),
                team=(1.5, 2, 2.5, 3, 3.5, 4)) -> Dict[tuple, float]:
    """Честные шансы рынков ОСНОВНОГО времени по матрице счёта 60 минут.
    Для линий с возвратом (целые) — шанс без учёта возврата: выигрыш/(выигрыш+проигрыш),
    тогда «брать от» = 1.01/шанс, как у обычной ставки.
    Ключи: ('reg1x2', side), ('regdc', '1X'|'X2'|'12'), ('regtot', over|under, ln),
    ('regsp', side, pt), ('team', home|away, over|under, ln)."""
    sgn = lambda x: (x > 0) - (x < 0)
    out: Dict[tuple, float] = {}

    def put(key, cond):
        w, l = _wl(m, cond)
        if w + l > 1e-9:
            out[key] = w / (w + l)
    put(("reg1x2", "home"), lambda i, j: 1 if i > j else -1)
    put(("reg1x2", "draw"), lambda i, j: 1 if i == j else -1)
    put(("reg1x2", "away"), lambda i, j: 1 if j > i else -1)
    put(("regdc", "1X"), lambda i, j: 1 if i >= j else -1)
    put(("regdc", "X2"), lambda i, j: 1 if j >= i else -1)
    put(("regdc", "12"), lambda i, j: 1 if i != j else -1)
    for ln in totals:
        put(("regtot", "over", f"{ln:g}"), lambda i, j, ln=ln: sgn(i + j - ln))
        put(("regtot", "under", f"{ln:g}"), lambda i, j, ln=ln: sgn(ln - i - j))
    for pt in spreads:
        put(("regsp", "home", f"{pt:g}"), lambda i, j, pt=pt: sgn(i - j + pt))
        put(("regsp", "away", f"{pt:g}"), lambda i, j, pt=pt: sgn(j - i + pt))
    for ln in team:
        put(("team", "home", "over", f"{ln:g}"), lambda i, j, ln=ln: sgn(i - ln))
        put(("team", "home", "under", f"{ln:g}"), lambda i, j, ln=ln: sgn(ln - i))
        put(("team", "away", "over", f"{ln:g}"), lambda i, j, ln=ln: sgn(j - ln))
        put(("team", "away", "under", f"{ln:g}"), lambda i, j, ln=ln: sgn(ln - j))
    return out


def reg_label(key: tuple, home: str, away: str) -> str:
    """Подпись ставки основного времени (её же понимает picks.settle_us)."""
    k = key[0]
    name = lambda s: home if s == "home" else away
    if k == "reg1x2":
        return "Ничья (осн. время)" if key[1] == "draw" else f"Победа {name(key[1])} (осн. время)"
    if k == "regdc":
        return {"1X": f"{home} не проиграет (осн. время)", "X2": f"{away} не проиграет (осн. время)",
                "12": "Не будет ничьей (осн. время)"}[key[1]]
    if k == "regtot":
        return f"{'ТБ' if key[1] == 'over' else 'ТМ'} {key[2]} (осн. время)"
    if k == "regsp":
        return f"Фора {name(key[1])} {float(key[2]):+g} (осн. время)"
    if k == "team":
        return f"{name(key[1])} {'ИТБ' if key[2] == 'over' else 'ИТМ'} {key[3]} (осн. время)"
    return str(key)
