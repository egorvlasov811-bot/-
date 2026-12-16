"""Экспрессы с максимальным шансом захода — из итоговых прогнозов сервиса.

Ноги берутся из «надёжного меню»: победа фаворита, двойной шанс, тоталы
(больше 1.5 / меньше 3.5 / 2.5), «обе забьют». Из каждого матча — ОДНА нога
(самая вероятная): исходы одного матча связаны, перемножать их нельзя.
Матчи между собой считаем независимыми: P(экспресса) = произведение P ног.

Вероятности — из честной линии (Pinnacle/среднее без маржи) для исходов,
которые в ней есть, иначе итоговая матрица. Кэфы — СРЕДНИЕ по конторам:
экспресс ставится в одной конторе, лучшие цены разных контор в один купон не
собрать. Двойной шанс в линии The Odds API не котируется — его цена
собирается из кэфов двух исходов: 1/(1/k1 + 1/k2) (примерно так его и
считает контора). Для исходов вне линии (ТБ 1.5, «обе забьют») — оценка.

Честно: высокий шанс захода = низкий кэф, а маржа в экспрессе умножается.
Такие экспрессы в долгую в среднем убыточны; EV показывается в каждом варианте.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .value import kelly_fraction

MIN_PROB = 0.60      # нога слабее — не «надёжная»
MIN_PRICE = 1.20     # нога дешевле почти ничего не добавляет к кэфу, но рискует
PRICED_SLACK = 0.03  # уступка в вероятности ради ноги с реальным кэфом
# типичная маржа контор на дополнительных линиях (ТБ 1.5, ТМ 3.5, «обе
# забьют»), которых нет в нашей линии: оценка цены = справедливый / (1+маржа)
EST_MARGIN = 0.06


@dataclass
class Leg:
    match: str
    competition: str
    kickoff: str
    market: str
    selection: str
    prob: float
    price: Optional[float]   # лучший реальный кэф (None — в линии нет)
    fixture_id: Optional[int] = None

    @property
    def fair(self) -> float:
        return 1.0 / self.prob

    @property
    def price_or_fair(self) -> float:
        return self.price or self.fair

    @property
    def est_price(self) -> float:
        """Реальный кэф, а если его нет в линии — оценка с типичной маржой."""
        return self.price or self.fair / (1.0 + EST_MARGIN)


@dataclass
class Express:
    title: str
    legs: List[Leg]

    @property
    def prob(self) -> float:
        p = 1.0
        for l in self.legs:
            p *= l.prob
        return p

    @property
    def price(self) -> float:
        """Кэф экспресса: реальные кэфы ног, для ног без линии — оценка."""
        k = 1.0
        for l in self.legs:
            k *= l.est_price
        return k

    @property
    def estimated(self) -> bool:
        """Есть ли в экспрессе ноги с оценочным (не из линии) кэфом."""
        return any(l.price is None for l in self.legs)

    @property
    def fair(self) -> float:
        return 1.0 / self.prob

    @property
    def ev(self) -> float:
        return self.prob * self.price - 1.0


# True — экспрессы только из тоталов и «обе забьют» (без исхода матча)
FOCUS_ONLY = False


def _dutch(*odds) -> Optional[float]:
    if not all(odds):
        return None
    return round(1.0 / sum(1.0 / float(o) for o in odds), 3)


def _fair_probs(d: dict):
    """Вероятности честной линии без маржи: (1X2 | None, {линия: P(больше)})."""
    from .market_model import market_probs
    p1x2, overs = market_probs(d.get("fair_odds") or {},
                               (d.get("book_odds") or {}).get("pinnacle"))
    return p1x2, {f"{k:g}" if "." in f"{k:g}" else f"{k:g}.0": v
                  for k, v in overs.items()}


def candidate_legs(d: dict) -> List[Leg]:
    """Все ноги «надёжного меню» для матча из разбора сервиса.

    Вероятность исхода, который есть в честной линии (1X2, двойной шанс из
    1X2, тоталы), берётся ИЗ ЛИНИИ: матрица счёта повторяет её неточно, и
    расхождение выглядело бы как ложный перевес. Для исходов вне линии (ТБ 1.5,
    «обе забьют») — итоговая матрица.
    """
    label = f"{d['home']} — {d['away']}"
    comp, ko = d.get("competition", ""), d.get("kickoff", "")
    fid = d.get("fixture_id")
    # экспресс ставится в ОДНОЙ конторе: цены — средние по конторам, а не
    # лучшие по каждой ноге (их в одном купоне не собрать)
    book = d.get("avg_odds") or d.get("odds") or {}
    x = book.get("1x2") or {}
    tot = book.get("totals") or {}
    fair1x2, fair_over = _fair_probs(d)
    p = fair1x2 or d["1x2"]
    dc = ({"1X": p["home"] + p["draw"], "12": p["home"] + p["away"],
           "X2": p["draw"] + p["away"]} if fair1x2 else d["double_chance"])
    out = [
        Leg(label, comp, ko, "1X2", f"П1 ({d['home']})", p["home"], x.get("home")),
        Leg(label, comp, ko, "1X2", f"П2 ({d['away']})", p["away"], x.get("away")),
        Leg(label, comp, ko, "Двойной шанс", "1X", dc["1X"],
            _dutch(x.get("home"), x.get("draw"))),
        Leg(label, comp, ko, "Двойной шанс", "X2", dc["X2"],
            _dutch(x.get("draw"), x.get("away"))),
        Leg(label, comp, ko, "Двойной шанс", "12", dc["12"],
            _dutch(x.get("home"), x.get("away"))),
        Leg(label, comp, ko, "BTTS", "Обе забьют: да", d["btts"]["yes"], None),
        Leg(label, comp, ko, "BTTS", "Обе забьют: нет", d["btts"]["no"], None),
    ]
    for line, sides in d["totals"].items():
        t = tot.get(line) or tot.get(f"{float(line):g}") or {}
        over = fair_over.get(line, sides["over"])
        out.append(Leg(label, comp, ko, f"Тотал {line}", f"ТБ {line}",
                       over, t.get("over")))
        out.append(Leg(label, comp, ko, f"Тотал {line}", f"ТМ {line}",
                       1.0 - over, t.get("under")))
    if FOCUS_ONLY:
        out = [l for l in out if l.market not in ("1X2", "Двойной шанс")]
    for l in out:
        l.fixture_id = fid
    return out


def best_leg(d: dict, min_prob: float = MIN_PROB,
             min_price: float = MIN_PRICE) -> Optional[Leg]:
    """Самая вероятная нога матча с кэфом не ниже min_price.

    При равных шансах предпочитаем ногу с реальным кэфом (его можно поставить).
    """
    legs = [l for l in candidate_legs(d)
            if l.prob >= min_prob and l.price_or_fair >= min_price]
    if not legs:
        return None
    legs.sort(key=lambda l: (round(l.prob, 3), l.price is not None), reverse=True)
    top = legs[0]
    if top.price is None:
        # исход с реальным кэфом можно поставить и проверить — берём его,
        # если он уступает по вероятности не больше PRICED_SLACK
        priced = [l for l in legs if l.price is not None
                  and l.prob >= top.prob - PRICED_SLACK]
        if priced:
            return priced[0]
    return top


def build(analyses: Sequence[dict], *, min_prob: float = MIN_PROB,
          min_price: float = MIN_PRICE) -> Tuple[List[Express], int]:
    """Варианты экспрессов, отсортированные по шансу захода.

    Возвращает (варианты, сколько матчей дали надёжную ногу).
    """
    legs = [l for l in (best_leg(d, min_prob, min_price) for d in analyses) if l]
    legs.sort(key=lambda l: l.prob, reverse=True)
    out: List[Express] = []
    seen = set()

    def add(title: str, ls: List[Leg]) -> None:
        key = tuple(sorted((l.match, l.selection) for l in ls))
        if len(ls) >= 2 and key not in seen:
            seen.add(key)
            out.append(Express(title, list(ls)))

    for k in (2, 3, 4):
        if len(legs) >= k:
            add(f"Самый надёжный на {k}", legs[:k])
    if len(legs) >= 6:
        add("Альтернатива на 3 (другие матчи)", legs[3:6])
    return out, len(legs)


# --------------------------------------------- экспресс под целевой кэф (3, 5…)
TARGET_MIN_LEG_PROB = 0.35   # без «лотерейных» ног
_BIN = 0.005                 # шаг сетки по log(кэфа)


def build_target(analyses: Sequence[dict], target: float, *, min_legs: int = 2,
                 max_legs: int = 5, min_leg_prob: float = TARGET_MIN_LEG_PROB,
                 top: int = 3) -> List[Express]:
    """Экспрессы с МАКСИМАЛЬНЫМ шансом захода при кэфе ≥ target.

    Рюкзак по log(кэфа): максимизируем Σ log P при Σ log кэф ≥ log target,
    одна нога на матч, число ног min_legs..max_legs. Решение — лучшее для
    каждого числа ног; возвращаются top вариантов по шансу.

    Почему не «набрать надёжных до нужного кэфа»: маржа есть в каждой ноге и
    в экспрессе умножается, поэтому при том же кэфе меньше ног с хорошей ценой
    почти всегда дают больший шанс захода, чем много ног по 1.15.
    """
    import math
    goal = math.log(target)
    cap = int(round(goal / _BIN))          # всё, что ≥ target, — в одну ячейку
    matches = []
    for d in analyses:
        legs = [l for l in candidate_legs(d)
                if l.prob >= min_leg_prob and l.est_price > 1.01]
        if legs:
            matches.append(legs)
    # dp[k][b] = (Σ log P, ноги) — лучшее для k ног и «накопленного кэфа» b
    dp: List[Dict[int, Tuple[float, tuple]]] = [dict() for _ in range(max_legs + 1)]
    dp[0][0] = (0.0, ())
    for legs in matches:
        for k in range(max_legs - 1, -1, -1):     # одна нога на матч
            for b, (lp, chosen) in list(dp[k].items()):
                for l in legs:
                    nb = min(cap, b + int(round(math.log(l.est_price) / _BIN)))
                    val = lp + math.log(l.prob)
                    cur = dp[k + 1].get(nb)
                    if cur is None or val > cur[0]:
                        dp[k + 1][nb] = (val, chosen + (l,))
    out = []
    for k in range(min_legs, max_legs + 1):
        hit = dp[k].get(cap)
        if hit:
            e = Express(f"Кэф ≥{target:g} на {k}", list(hit[1]))
            if e.price >= target * 0.99:
                out.append(e)
    out.sort(key=lambda e: e.prob, reverse=True)
    return out[:top]


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_text(variants: List[Express], considered: int, matches: int,
                target: Optional[float] = None) -> str:
    """Текст для Telegram (HTML)."""
    if not variants:
        return ("Не набралось подходящих исходов "
                f"(матчей просмотрено: {matches}). Попробуй другой турнир или позже.")
    if target:
        lines = [f"<b>Экспрессы с кэфом ≥{target:g} и макс. шансом захода</b> "
                 f"(матчей: {matches})",
                 "Чем меньше событий, тем меньше маржи — поэтому при том же кэфе "
                 "2–3 события обычно заходят чаще, чем 5–6 «надёжных»."]
    else:
        lines = [f"<b>Экспрессы с макс. шансом захода</b> "
                 f"(матчей: {matches}, надёжных исходов: {considered})"]
    for e in variants:
        approx = "≈" if e.estimated else ""
        lines += ["", f"<b>{_esc(e.title)}</b> — заход {_pct(e.prob)}, "
                      f"кэф {approx}{e.price:.2f}, EV {approx}{e.ev * 100:+.0f}%"]
        for l in e.legs:
            k = f"{l.price:.2f}" if l.price else f"≈{l.est_price:.2f}*"
            lines.append(f"• {_esc(l.match)}: {_esc(l.selection)} — "
                         f"{_pct(l.prob)} @ {k}")
    lines += ["",
              "<i>Шанс — по честной линии без маржи. Кэфы — средние по конторам "
              "(экспресс ставится в одной конторе); * — исхода нет в нашей линии, "
              "кэф — оценка (справедливый минус ~6% маржи). Сверь у своей конторы. "
              "Маржа в экспрессе умножается: в долгую такие ставки в среднем "
              "в минусе. Это самые вероятные комбинации, а не верняк.</i>"]
    return "\n".join(lines)


def to_dict(variants: List[Express]) -> List[dict]:
    return [{"title": e.title, "prob": round(e.prob, 4),
             "price": round(e.price, 3), "estimated": e.estimated,
             "fair": round(e.fair, 3), "ev": round(e.ev, 4),
             "legs": [{"match": l.match, "competition": l.competition,
                       "kickoff": l.kickoff, "market": l.market,
                       "selection": l.selection, "prob": round(l.prob, 4),
                       "price": l.price, "est_price": round(l.est_price, 3),
                       "fair": round(l.fair, 3)} for l in e.legs]}
            for e in variants]


# ============================================================================
# Институциональные value-экспрессы (Блок А ТЗ): двойники и тройники с EV ≥ 6%
# ============================================================================
VALUE_MAX_LEGS = 3          # только двойники и тройники; 4+ события запрещены
MIN_LEG_EV = 0.04           # индивидуальный EV каждой ноги ≥ +4%
MIN_COMBINED_EV = 0.06      # комбинированный EV экспресса ≥ +6%
EXPRESS_KELLY_FRAC = 0.25   # дробный Келли
# потолок доли банка: двойник 0.3–0.5%, тройник 0.2–0.3%
EXPRESS_STAKE_CAPS = {2: 0.005, 3: 0.003}
STOP_WINDOW_MIN = 10        # стоп-лист: T-10 минут до старта


def combined_ev(evs: Sequence[float]) -> float:
    """(1 + EV_1) * (1 + EV_2) * (1 + EV_3) - 1 для независимых ног."""
    acc = 1.0
    for ev in evs:
        acc *= 1.0 + ev
    return acc - 1.0


def combined_prob(probs: Sequence[float]) -> float:
    """Prob_1 * Prob_2 * Prob_3 (для SGP — модельная joint probability)."""
    acc = 1.0
    for p in probs:
        acc *= p
    return acc


def express_stake_cap(n_legs: int) -> float:
    if n_legs > VALUE_MAX_LEGS:
        raise ValueError("Экспрессы из 4+ событий запрещены")
    return EXPRESS_STAKE_CAPS.get(n_legs, 0.0)


def express_stake_pct(n_legs: int, prob: float, odds: float,
                      kelly_frac: float = EXPRESS_KELLY_FRAC) -> float:
    """Дробный Келли с жёстким потолком: двойник ≤ 0.5%, тройник ≤ 0.3% банка."""
    cap = express_stake_cap(n_legs)
    if cap <= 0.0 or odds <= 1.0:
        return 0.0
    return min(kelly_fraction(prob, odds, kelly_frac, cap), cap)


@dataclass
class ValueLeg:
    """Нога value-экспресса (одинар с индивидуальным EV ≥ 4%)."""

    home: str
    away: str
    start: str
    league: str
    market: str
    side: str
    point: str
    prob: float
    odds: float
    joint_prob: Optional[float] = None   # SGP: совместная вероятность модели
    injured: bool = False                # травма ключевого игрока / вратарь не подтв.
    b2b: bool = False                    # back-to-back (учтён моделью)

    @property
    def ev(self) -> float:
        return self.prob * self.odds - 1.0

    @property
    def match_key(self) -> tuple:
        return (self.home, self.away, self.start[:10])

    def label(self) -> str:
        from .value_bets import bet_label
        return bet_label({"home": self.home, "away": self.away,
                          "market": self.market, "side": self.side,
                          "point": self.point})

    def short(self) -> str:
        return f"{self.home}—{self.away} {self.label()} ({self.odds:.2f})"


@dataclass
class ValueExpress:
    """Готовый value-экспресс (двойник или тройник)."""

    legs: List[ValueLeg]
    prob: float
    odds: float
    ev: float
    stake_pct: float

    @property
    def n_legs(self) -> int:
        return len(self.legs)

    @property
    def kind(self) -> str:
        return {2: "Двойник", 3: "Тройник"}.get(self.n_legs, f"Экспресс {self.n_legs}")

    def leg_keys(self) -> Set[tuple]:
        return {(l.home, l.away, l.market, l.side, str(l.point)) for l in self.legs}


def make_value_leg(row: dict) -> ValueLeg:
    if isinstance(row, ValueLeg):
        return row
    odds = float(row["odds"])
    prob = float(row["prob"])
    return ValueLeg(
        home=row["home"], away=row["away"], start=row["start"],
        league=row.get("league") or row.get("competition") or "",
        market=row["market"], side=row["side"], point=str(row.get("point") or ""),
        prob=prob, odds=odds, joint_prob=row.get("joint_prob"),
        injured=bool(row.get("injured", False)), b2b=bool(row.get("b2b", False)))


def leg_stop_reason(leg: ValueLeg, *, now: Optional[datetime] = None,
                    blocked_matches: Sequence[tuple] = (),
                    decayed: Sequence[dict] = ()) -> Optional[str]:
    """Причина стоп-листа для ноги: T-10 мин, травма, падение кэфа, блок аудита."""
    now = now or datetime.now(timezone.utc)
    try:
        start = datetime.fromisoformat((leg.start or "").replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if start <= now + timedelta(minutes=STOP_WINDOW_MIN):
            return f"T-{STOP_WINDOW_MIN} мин до старта"
    except ValueError:
        return "некорректное время старта"
    if leg.injured:
        return "травма / состав не подтверждён"
    bset = set(blocked_matches)
    if leg.match_key in bset or (leg.home, leg.away) in bset:
        return "матч в стоп-листе"
    for d in decayed:
        if (d.get("home"), d.get("away")) == (leg.home, leg.away) and \
                d.get("market") == leg.market and d.get("side") == leg.side:
            return "кэф упал, EV исчез"
    return None


def express_stopped(legs: Sequence[ValueLeg], *, now: Optional[datetime] = None,
                    blocked_matches: Sequence[tuple] = (),
                    decayed: Sequence[dict] = ()) -> bool:
    """Весь экспресс аннулируется, если хотя бы одна нога попала в стоп-лист."""
    return any(leg_stop_reason(l, now=now, blocked_matches=blocked_matches,
                               decayed=decayed) for l in legs)


def combine_value_legs(legs: Sequence[ValueLeg], *,
                       kelly_frac: float = EXPRESS_KELLY_FRAC,
                       joint_prob: Optional[float] = None) -> ValueExpress:
    """Собирает экспресс: разные матчи — перемножение; один матч (SGP) —
    только при явной joint probability от модели."""
    if not (2 <= len(legs) <= VALUE_MAX_LEGS):
        raise ValueError("Допустимы только двойники и тройники (2–3 события)")
    matches = [l.match_key for l in legs]
    if len(set(matches)) < len(matches):
        if joint_prob is None or joint_prob <= 0:
            raise ValueError("SGP без явной joint probability запрещён")
        prob = joint_prob
    else:
        prob = combined_prob([l.prob for l in legs])
    odds = 1.0
    for l in legs:
        odds *= l.odds
    ev = prob * odds - 1.0
    return ValueExpress(legs=list(legs), prob=prob, odds=odds, ev=ev,
                        stake_pct=express_stake_pct(len(legs), prob, odds, kelly_frac))


def build_value_expresses(
    rows: Sequence[dict],
    *,
    max_legs: int = VALUE_MAX_LEGS,
    min_leg_ev: float = MIN_LEG_EV,
    min_combined_ev: float = MIN_COMBINED_EV,
    kelly_frac: float = EXPRESS_KELLY_FRAC,
    now: Optional[datetime] = None,
    blocked_matches: Sequence[tuple] = (),
    decayed: Sequence[dict] = (),
    sgp_joint: Optional[dict] = None,
) -> List[ValueExpress]:
    """Генерирует все комбинации 2..max_legs событий и фильтрует по EV.

    * нога берётся только с EV ≥ min_leg_ev (4%) и вне стоп-листа;
    * приоритет — независимые матчи (одна нога на матч); SGP из одного матча
      допускается только если в sgp_joint явно задана совместная вероятность;
    * экспресс отбрасывается, если комбинированный EV < min_combined_ev (6%).
    """
    if max_legs > VALUE_MAX_LEGS:
        raise ValueError("Экспрессы из 4+ событий запрещены")
    if max_legs < 2:
        return []
    now = now or datetime.now(timezone.utc)
    by_match: Dict[tuple, List[ValueLeg]] = {}
    for r in rows:
        leg = make_value_leg(r)
        if leg.ev < min_leg_ev or leg_stop_reason(
                leg, now=now, blocked_matches=blocked_matches, decayed=decayed):
            continue
        by_match.setdefault(leg.match_key, []).append(leg)
    for legs in by_match.values():
        legs.sort(key=lambda l: (-l.ev, -l.prob))

    out: List[ValueExpress] = []
    seen: Set[tuple] = set()
    keys = sorted(by_match)
    for k in range(2, max_legs + 1):
        for mcombo in itertools.combinations(keys, k):
            # лучшая нога каждого матча даёт максимум Combined EV для набора матчей
            expr = combine_value_legs([by_match[m][0] for m in mcombo],
                                      kelly_frac=kelly_frac)
            if expr.ev >= min_combined_ev:
                seen.add(tuple(sorted(expr.leg_keys())))
                out.append(expr)
    if sgp_joint:
        singles = [l for ls in by_match.values() for l in ls]
        for pair in itertools.combinations(singles, 2):
            if pair[0].match_key != pair[1].match_key:
                continue
            jk = frozenset({(pair[0].home, pair[0].away, pair[0].market, pair[0].side, pair[0].point),
                            (pair[1].home, pair[1].away, pair[1].market, pair[1].side, pair[1].point)})
            jp = sgp_joint.get(jk)
            if not jp:
                continue
            try:
                expr = combine_value_legs(list(pair), kelly_frac=kelly_frac, joint_prob=jp)
            except ValueError:
                continue
            sig = tuple(sorted(expr.leg_keys()))
            if expr.ev >= min_combined_ev and sig not in seen:
                seen.add(sig)
                out.append(expr)
    out.sort(key=lambda e: (-e.ev, -e.prob))
    return out


def value_express_to_dict(e: ValueExpress) -> dict:
    return {
        "type": e.kind, "n_legs": e.n_legs, "odds": round(e.odds, 3),
        "prob": round(e.prob, 4), "ev": round(e.ev, 4),
        "stake_pct": round(e.stake_pct, 5),
        "legs": [{"league": l.league, "home": l.home, "away": l.away,
                  "start": l.start, "bet": l.label(), "market": l.market,
                  "side": l.side, "point": l.point,
                  "prob": round(l.prob, 4), "odds": l.odds,
                  "ev": round(l.ev, 4)} for l in e.legs],
    }


def render_value_table(exps: Sequence[ValueExpress], *,
                       bankroll: Optional[float] = None,
                       limit: int = 20) -> str:
    """Таблица CLI: [Тип] | [События (Кэф)] | Общий Кэф | Общий EV | Prob | Ставка."""
    if not exps:
        return "Подходящих экспрессов нет (нужно ≥2 будущих матчей с EV ноги ≥4% и EV экспресса ≥6%)."
    lines = [f"{'Тип':<9} | {'События (Кэф)':<68} | {'Общий Кэф':>9} | "
             f"{'Общий EV':>8} | {'Prob':>6} | Ставка",
             "-" * 122]
    for e in exps[:limit]:
        legs_s = " + ".join(f"{l.home}—{l.away} {l.label()} ({l.odds:.2f})" for l in e.legs)
        stake = f"{e.stake_pct * 100:.2f}% банка"
        if bankroll:
            stake += f" (~{bankroll * e.stake_pct:.0f} ₽)"
        lines.append(f"{e.kind:<9} | {legs_s[:68]:<68} | {e.odds:>9.2f} | "
                     f"{e.ev * 100:>+7.1f}% | {e.prob * 100:>5.1f}% | {stake}")
    return "\n".join(lines)


def render_value_markdown(exps: Sequence[ValueExpress], *, limit: int = 5) -> str:
    """Блок Telegram (Markdown): «💎 Рекомендуемые двойники/комбо»."""
    if not exps:
        return ""
    nums = ("1️⃣", "2️⃣", "3️⃣")
    lines = ["💎 *Рекомендуемые двойники/комбо*", ""]
    for e in exps[:limit]:
        lines.append(f"💎 *{e.kind} (EV: {e.ev * 100:+.1f}%)*")
        for i, l in enumerate(e.legs):
            lbl = l.label()
            for ch in ("*", "_", "`"):
                lbl = lbl.replace(ch, "\\" + ch)
            lines.append(f"{nums[i]} {lbl} (Кэф: {l.odds:.2f}, "
                         f"Prob: {l.prob * 100:.0f}%)")
        lines.append(f"📊 *Итоговый кэф:* {e.odds:.2f} | *Общая вероятность:* "
                     f"{e.prob * 100:.1f}%")
        lines.append(f"💰 *Рекомендуемая ставка:* {e.stake_pct * 100:.1f}% банка")
        lines.append("")
    return "\n".join(lines).rstrip()
