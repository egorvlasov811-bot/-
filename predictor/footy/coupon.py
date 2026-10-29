"""Калькулятор купона: «стоит ли брать эту ставку/экспресс по такому кэфу».

Матрица счёта P[i][j] строится из λ разбора и подгоняется (IPF) под честную
линию — 1X2, тотал 2.5 и «обе забьют». Из неё считается ЛЮБОЕ сочетание
исходов одного матча («Ливерпуль не проиграет и обе забьют», «победа и ТБ
2.5», фора, инд. тотал) с учётом корреляции. Матчи экспресса независимы.
Карточки/угловые — по линии/модели props, независимо от счёта, с поправкой
COMBO_ADJ при «победе».

Формат (одна строка — одна ставка; матч, двоеточие, ставка, кэф):
    Ливерпуль - Вильярреал: Ливерпуль не проиграет и обе забьют 1.90
    ПСЖ - Барселона: ТБ 3 @1.24
Целые линии (ТБ 3, Ф1 -1) — с возвратом при ровном счёте.
"""

from __future__ import annotations

import re
from functools import lru_cache
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from . import poisson
from . import teams as tm
from .ru_names import ru

# исход ноги на счёте i:j: 1 — выигрыш, 0.5 — возврат, 0 — проигрыш
Outcome = Callable[[int, int], float]


class CouponError(ValueError):
    pass


# ------------------------------------------------------------------ матрица
def fitted_matrix(d: dict, max_goals: int = 10, iters: int = 60) -> List[List[float]]:
    """Матрица счёта из λ, подогнанная под итоговые 1X2, ТБ 2.5 и ОЗ разбора."""
    lam = d["lambda"]
    m = poisson.score_matrix(lam["home"], lam["away"], max_goals)
    parts: List[Tuple[Callable[[int, int], object], Dict[object, float]]] = []
    p = d.get("1x2") or {}
    if all(k in p for k in ("home", "draw", "away")):
        parts.append((lambda i, j: "home" if i > j else "draw" if i == j else "away", p))
    o = ((d.get("totals") or {}).get("2.5") or {}).get("over")
    if o:
        parts.append((lambda i, j: (i + j) > 2.5, {True: o, False: 1 - o}))
    b = (d.get("btts") or {}).get("yes")
    if b:
        parts.append((lambda i, j: i > 0 and j > 0, {True: b, False: 1 - b}))
    n = len(m)
    for _ in range(iters):
        for key, target in parts:
            mass: Dict[object, float] = {}
            for i in range(n):
                for j in range(n):
                    k = key(i, j)
                    mass[k] = mass.get(k, 0.0) + m[i][j]
            for i in range(n):
                for j in range(n):
                    k = key(i, j)
                    if mass.get(k) and k in target:
                        m[i][j] *= target[k] / mass[k]
    s = sum(map(sum, m))
    return [[x / s for x in row] for row in m]


# ------------------------------------------------------------------ разбор ставки
NUM = r"(\d+(?:[.,]\d+)?)"


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _stems(name: str) -> List[str]:
    out = []
    for nm in {name, ru(name)}:
        for w in re.findall(r"[\w']+", tm.normalize(nm) if nm.isascii() else nm.lower()):
            if len(w) >= 4 and w not in ("club", "city", "united", "real", "sport", "sporting"):
                out.append(w[:5])
            elif len(w) == 3 and not nm.isascii():   # «ПСЖ», «КПР»
                out.append(w)
    return out


def _side_in(text: str, d: dict) -> Optional[str]:
    """Какую команду упоминает текст: 'home'/'away'/None."""
    t = text.lower().replace("ё", "е")
    if not t.isascii():   # «Левски» -> levski: клубы без русского названия
        t += " " + tm.normalize(tm.translit(t).replace("kh", "h"))
    hits = {}
    for side in ("home", "away"):
        st = _stems(d[side])
        hits[side] = sum(1 for s in st if s in t)
    if hits["home"] == hits["away"]:
        return None
    return "home" if hits["home"] > hits["away"] else "away"


def _line_outcome(x: float, line: float, over: bool) -> float:
    if x == line:
        return 0.5
    return 1.0 if (x > line) == over else 0.0


@dataclass
class Leg:
    label: str
    score: Optional[Outcome] = None        # условие на счёт
    prop: Optional[Tuple[str, float, bool]] = None   # (corners|cards, линия, over)


def parse_condition(text: str, d: dict, default_side: Optional[str] = None) -> Leg:
    """Одно условие («обе забьют», «Ливерпуль не проиграет», «ТБ 2.5»…).
    default_side — команда из предыдущего условия («Дортмунд победа и инд.
    тотал > 1.5» — тотал Дортмунда)."""
    t = text.lower().replace("ё", "е").strip(" -–—:")
    t = re.sub(r"\s*-\s*да$", "", t).strip()
    no = bool(re.search(r"(-|\s)нет$", t))
    t = re.sub(r"\s*-?\s*нет$", "", t).strip()
    side = _side_in(t, d) or default_side
    sname = {"home": ru(d["home"]), "away": ru(d["away"])}

    # карточки / угловые
    kind = "cards" if re.search(r"карт|ж/к|желт", t) else \
        "corners" if re.search(r"углов", t) else None
    if kind:
        m = re.search(r"(тб|тм|больше|меньше|>|<|over|under)\s*\(?\s*" + NUM, t)
        if not m:
            raise CouponError(f"не понял линию: «{text}»")
        over = m.group(1) in ("тб", "больше", ">", "over")
        ln = _num(m.group(2))
        if ln % 1 != 0.5:
            raise CouponError("для карточек/угловых считаю только линии x.5")
        word = "Ж/К" if kind == "cards" else "Угловые"
        return Leg(f"{word} {'ТБ' if over else 'ТМ'} {ln:g}", prop=(kind, ln, over))

    # обе забьют
    if "обе" in t and "заб" in t:
        yes = not (no or "не заб" in t)
        f = (lambda i, j: float(i > 0 and j > 0)) if yes else (lambda i, j: float(not (i > 0 and j > 0)))
        return Leg(f"Обе забьют: {'да' if yes else 'нет'}", score=f)

    # инд. тотал
    m = re.search(r"(?:ит|инд\.?\s*тотал|индивидуальн\w*\s*тотал)\s*([бм]|больше|меньше|>|<)?\s*([12])?\s*"
                  r"(больше|меньше|>|<)?\s*\(?\s*" + NUM, t)
    if m:
        op = m.group(1) or m.group(3) or ">"
        over = op in ("б", "больше", ">")
        sd = {"1": "home", "2": "away"}.get(m.group(2) or "", side)
        if sd is None:
            raise CouponError(f"чей инд. тотал? «{text}»")
        ln = _num(m.group(4))
        f = (lambda i, j, s=sd, L=ln, o=over: _line_outcome(i if s == "home" else j, L, o))
        return Leg(f"ИТ{'Б' if over else 'М'} {sname[sd]} {ln:g}", score=f)

    # тотал матча
    m = re.search(r"(?:^|\s|\()(тб|тм|тотал\s*(?:больше|меньше|>|<)|больше|меньше|over|under|>|<)\s*\(?\s*" + NUM, t)
    if m:
        over = bool(re.search(r"тб|больше|over|>", m.group(1)))
        ln = _num(m.group(2))
        f = (lambda i, j, L=ln, o=over: _line_outcome(i + j, L, o))
        return Leg(f"{'ТБ' if over else 'ТМ'} {ln:g}", score=f)

    # фора
    m = re.search(r"(?:ф|фора)\s*([12])?\s*\(?\s*([+-]?\s*\d+(?:[.,]\d+)?)", t)
    if m:
        sd = {"1": "home", "2": "away"}.get(m.group(1) or "", side)
        if sd is None:
            raise CouponError(f"чья фора? «{text}»")
        h = _num(m.group(2).replace(" ", ""))
        if (h * 2) % 1:
            raise CouponError("азиатские четвертные форы (±0.25/0.75) не считаю")
        f = (lambda i, j, s=sd, H=h: _line_outcome((i - j) if s == "home" else (j - i), -H, True))
        return Leg(f"Ф{'1' if sd == 'home' else '2'} ({h:+g})", score=f)

    # исход
    codes = {"п1": "1", "w1": "1", "1": "1", "п2": "2", "w2": "2", "2": "2",
             "x": "x", "х": "x", "ничья": "x", "1x": "1x", "1х": "1x",
             "x2": "x2", "х2": "x2", "12": "12"}
    code = None
    tt = re.sub(r"\(.*?\)", "", t).strip()
    tt = re.sub(r"\s*(осн\.?\s*время|основное время)\s*", "", tt).strip()
    if tt in codes:
        code = codes[tt]
    elif "ничья" in t:
        code = "x"
    elif side and re.search(r"не проигр", t):
        code = "1x" if side == "home" else "x2"
    elif side and re.search(r"побед|выигр|п[12]?\b", t):
        code = "1" if side == "home" else "2"
    if code:
        f = {"1": lambda i, j: float(i > j), "2": lambda i, j: float(i < j),
             "x": lambda i, j: float(i == j), "1x": lambda i, j: float(i >= j),
             "x2": lambda i, j: float(i <= j), "12": lambda i, j: float(i != j)}[code]
        names = {"1": f"П1 ({sname['home']})", "2": f"П2 ({sname['away']})", "x": "Ничья",
                 "1x": f"1X ({sname['home']} не проиграет)",
                 "x2": f"X2 ({sname['away']} не проиграет)", "12": "12 (без ничьей)"}
        return Leg(names[code], score=f)
    raise CouponError(f"не понял ставку: «{text}»")


_PRICE_RE = re.compile(r"(?:@|кэф|коэф\w*|по)\s*" + NUM + r"\s*$")
_KEYWORD_BEFORE = re.compile(r"(тб|тм|больше|меньше|тотал|ит[бм]?[12]?|ф[12]?|фора|>|<|\(|over|under)\s*$")


def split_price(text: str) -> Tuple[str, Optional[float]]:
    """«… обе забьют 1.90» -> («… обе забьют», 1.9); «ТБ 2.5» -> (ТБ 2.5, None)."""
    t = text.strip()
    m = _PRICE_RE.search(t)
    if m:
        return t[:m.start()].strip(), _num(m.group(1))
    m = re.search(NUM + r"\s*$", t)
    if m and not _KEYWORD_BEFORE.search(t[:m.start()].lower()):
        p = _num(m.group(1))
        if 1.01 <= p <= 100:
            return t[:m.start()].strip(), p
    return t, None


def parse_bet(text: str, d: dict) -> List[Leg]:
    """«Ливерпуль не проиграет и обе забьют» -> [Leg, Leg]."""
    parts = re.split(r"\s+и\s+|\s*\+\s*|\s*&\s*|\s*;\s*", text.strip())
    legs, side = [], None
    for p in parts:
        if not p.strip():
            continue
        side = _side_in(p, d) or side
        legs.append(parse_condition(p, d, side))
    return legs


def split_match(line: str) -> Tuple[str, str, str]:
    """«Ливерпуль - Вильярреал: ставка» -> (home, away, ставка)."""
    m = re.match(r"^\s*(.+?)\s+(?:-|–|—|vs\.?)\s+(.+?)\s*[:|]\s*(.+)$", line)
    if not m:
        raise CouponError("формат: «Команда - Команда: ставка кэф»")
    return m.group(1).strip(), m.group(2).strip(), m.group(3).strip()


# ------------------------------------------------------------------ расчёт
def _prop_prob(d: dict, kind: str, line: float, over: bool) -> Optional[float]:
    x = ((d.get("props") or {}).get(kind)) or {}
    src = x.get("line") or {}
    p = src.get(str(line)) if src else None
    if p is None:
        p = src.get(f"{line:g}") if src else None
    if p is None:
        mo = (x.get("model") or {}).get("over") or {}
        p = mo.get(str(line), mo.get(f"{line:g}", mo.get(line)))
    if p is None:
        return None
    return p if over else 1 - p


@dataclass
class Priced:
    match: str
    legs: List[str]
    price: Optional[float]
    win: float                 # P(выигрыш)
    push: float = 0.0          # P(возврат)
    singles: List[float] = field(default_factory=list)
    note: str = ""

    @property
    def fair(self) -> float:
        """Честный кэф: при котором ожидание = 0 (учитывая возврат)."""
        return (1 - self.push) / self.win if self.win > 0 else float("inf")

    @property
    def ret(self) -> Optional[float]:
        """Возврат на 1₽ (1.00 — ноль, 0.90 — в среднем −10%)."""
        if self.price is None:
            return None
        return self.win * self.price + self.push


def price_bet(d: dict, legs: List[Leg], price: Optional[float]) -> Priced:
    from .service import COMBO_ADJ
    m = fitted_matrix(d)
    n = len(m)
    score_legs = [l for l in legs if l.score]
    prop_legs = [l for l in legs if l.prop]
    win = push = 0.0
    p_home = p_away = 0.0
    for i in range(n):
        for j in range(n):
            # любое условие не выполнено — проигрыш; иначе возврат, если где-то ровно линия
            v = min((l.score(i, j) for l in score_legs), default=1.0)
            if v == 1.0:
                win += m[i][j]
                p_home += m[i][j] * (i > j)
                p_away += m[i][j] * (i < j)
            elif v == 0.5:
                push += m[i][j]
    if not score_legs:
        win, push = 1.0, 0.0
    singles = []
    for l in score_legs:
        singles.append(sum(m[i][j] for i in range(n) for j in range(n) if l.score(i, j) == 1.0))
    note = ""
    for l in prop_legs:
        kind, ln, over = l.prop
        p = _prop_prob(d, kind, ln, over)
        if p is None:
            raise CouponError(f"нет линии/модели для «{l.label}»")
        singles.append(p)
        # «победа + ТБ карточек»: при победе хозяев/гостей тотал чуть другой
        adj = 1.0
        if score_legs and win > 0:
            sh, sa = p_home / win, p_away / win
            if sh > 0.95 or sa > 0.95:
                f = COMBO_ADJ[kind]["home" if sh > 0.95 else "away"]
                po = (p if over else 1 - p) * f
                adj = (po if over else 1 - po) / p
        win *= min(1.0, p * adj)
        push *= p
        note = "карточки/угловые — по линии, почти независимо от счёта"
    return Priced(f"{ru(d['home'])} — {ru(d['away'])}", [l.label for l in legs],
                  price, win, push, singles, note)


@dataclass
class Coupon:
    bets: List[Priced]
    total_price: Optional[float] = None
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def win(self) -> float:
        """P(весь экспресс сыграл без возвратов) — для одного события = win."""
        p = 1.0
        for b in self.bets:
            p *= b.win
        return p

    @property
    def price(self) -> Optional[float]:
        if self.total_price:
            return self.total_price
        if any(b.price is None for b in self.bets):
            return None
        x = 1.0
        for b in self.bets:
            x *= b.price
        return x

    @property
    def ret(self) -> Optional[float]:
        """Возврат на 1₽ с учётом возвратов (возврат ноги = кэф 1)."""
        if any(b.price is None for b in self.bets):
            if self.total_price and len(self.bets) == 1:
                return self.bets[0].win * self.total_price + self.bets[0].push
            return None
        x = 1.0
        for b in self.bets:
            x *= b.ret or 0.0
        if self.total_price:
            x *= self.total_price / self.price_product()
        return x

    def price_product(self) -> float:
        x = 1.0
        for b in self.bets:
            x *= b.price or 1.0
        return x

    @property
    def fair(self) -> float:
        x = 1.0
        for b in self.bets:
            x *= b.fair
        return x


def evaluate(service, text: str) -> Coupon:
    """Текст купона -> Coupon. Матч ищем в ближайших турнирах (service.find_match)."""
    lines = [l for l in (text or "").splitlines() if l.strip()]
    total = None
    bets, errors, pairs = [], [], []
    for line in lines:
        m = re.match(r"^\s*(?:итого|общий кэф|кэф экспресса|экспресс)\s*[:=]?\s*" + NUM + r"\s*$",
                     line.lower())
        if m:
            total = _num(m.group(1))
            continue
        try:
            h, a, bet = split_match(line)
            bet, price = split_price(bet)
            d = service.find_match(h, a)
            if d is None:
                raise CouponError(f"не нашёл матч «{h} - {a}» в ближайшие дни")
            bets.append(price_bet(d, parse_bet(bet, d), price))
            pairs.append((h, a))
        except CouponError as e:
            errors.append(f"{line.strip()[:60]} — {e}")
    from .theory import correlated
    return Coupon(bets, total, errors, correlated(pairs))


# ------------------------------------------------------------------ текст
def _verdict(ret: Optional[float]) -> str:
    if ret is None:
        return "кэф не указан — сверь с честным"
    if ret >= 1.01:
        return "✅ кэф выше честного"
    if ret >= 0.985:
        return "⚪ около честного — без перевеса"
    return f"❌ кэф занижен — в среднем {(ret - 1) * 100:+.0f}% от суммы"


SPLIT_WIN = 0.35        # экспресс заходит реже — советуем подумать об одинарах
SPLIT_LEGS = 3          # с 3 событий — всегда предлагаем одинары или пары
WEAK_RET = 0.97         # нога, которая сама по себе в среднем −3% и хуже


def split_advice(c: Coupon) -> Optional[str]:
    """Совет «разбей купон / убери ногу», когда так правильнее; None — купон нормальный.

    Без жёсткого правила на число событий: смотрим, теряет ли экспресс в
    среднем больше, чем те же ставки одинарами, и не тянет ли его вниз одна нога.
    """
    from . import style as st
    if len(c.bets) < 2:
        return None
    ps = [b.win for b in c.bets]
    one_miss = sum((1 - ps[i]) * _prod(ps[:i] + ps[i + 1:]) for i in range(len(ps)))
    weak = [b for b in c.bets if b.ret is not None and b.ret < WEAK_RET]
    rets = [b.ret for b in c.bets if b.ret is not None]
    singles_ret = sum(rets) / len(rets) if len(rets) == len(c.bets) else None
    many = len(c.bets) >= SPLIT_LEGS     # 3+ событий: по архиву именно они съедают плюс ног
    express_ok = c.ret is not None and c.ret >= 1.01 and not weak
    if not many and (express_ok or (c.ret is None and c.win >= SPLIT_WIN)):
        return None
    if not many and c.ret is not None and c.ret >= 0.985 and c.win >= SPLIT_WIN and not weak:
        return None
    out = ["💡 <b>Мой совет</b>"]
    if weak:
        out.append("Слабые ноги (кэф ниже честного): "
                   + "; ".join(f"{st.esc(b.match)} — {st.esc(' и '.join(b.legs))}" for b in weak)
                   + ". Без них купон честнее.")
    if many or c.win < SPLIT_WIN or (singles_ret is not None and c.ret is not None
                                     and singles_ret - c.ret >= 0.02):
        line = (f"Разбей на одинары: экспресс зайдёт в {st.pct(c.win)}, "
                f"а ровно одна нога подведёт в {st.pct(one_miss)} — так и сгорает купон. "
                f"Одинарами в среднем зайдёт {sum(ps):.1f} из {len(ps)}")
        if singles_ret is not None and c.ret is not None:
            line += (f", возврат {(singles_ret - 1) * 100:+.0f}% против "
                     f"{(c.ret - 1) * 100:+.0f}% у экспресса")
        if many:
            line += ". Либо пары по 2 события — максимум"
        out.append(line + ".")
    return "\n".join(out) if len(out) > 1 else None


def _prod(xs) -> float:
    x = 1.0
    for v in xs:
        x *= v
    return x


def render(c: Coupon) -> str:
    from . import style as st
    if not c.bets:
        return ("🧾 <b>Калькулятор купона</b>\n\n"
                + ("\n".join("⚠️ " + st.esc(e) for e in c.errors) + "\n\n" if c.errors else "")
                + "Пришли так (одна строка — одна ставка):\n"
                  "<code>/купон\nЛиверпуль - Вильярреал: Ливерпуль не проиграет и обе забьют 1.90\n"
                  "Штутгарт - Атлетико: X2 1.32</code>\n\n"
                  "Понимаю: П1/X/П2, 1X/X2/12, «победа», «не проиграет», обе забьют (да/нет), "
                  "ТБ/ТМ, ИТБ1/ИТМ2, инд. тотал команды, форы Ф1(-1.5), ж/к и угловые ТБ/ТМ x.5; "
                  "сочетания через «и» или «+». Общий кэф экспресса — строкой «итого 5.64».")
    out = ["🧾 <b>Калькулятор купона</b>", ""]
    for b in c.bets:
        out.append(f"⚽ <b>{st.esc(b.match)}</b>")
        out.append(st.esc(" и ".join(b.legs)))
        if len(b.singles) > 1:
            out.append("<i>по отдельности: " + ", ".join(st.pct(p) for p in b.singles)
                       + " → вместе " + st.pct(b.win) + "</i>")
        line = f"шанс <b>{st.pct(b.win)}</b>"
        if b.push > 0.005:
            line += f" (+{st.pct(b.push)} возврат)"
        line += f" · честный кэф <b>{b.fair:.2f}</b>"
        if b.price:
            line += f" · дают {b.price:.2f}"
        out.append(line)
        if len(c.bets) > 1 or not c.total_price:
            out.append(_verdict(b.ret))
        if b.note:
            out.append(f"<i>{st.esc(b.note)}</i>")
        out.append("")
    if len(c.bets) > 1:
        out.append(f"🎲 <b>Экспресс ×{len(c.bets)}</b>")
        line = f"шанс <b>{st.pct(c.win)}</b> (≈1 из {max(1, round(1 / c.win)) if c.win else '∞'})" \
               f" · честный кэф <b>{c.fair:.2f}</b>"
        if c.price:
            line += f" · дают {c.price:.2f}"
        out.append(line)
        out.append(_verdict(c.ret))
        if c.ret is not None and c.ret < 1:
            out.append(f"<i>Маржа конторы в экспрессе: {(1 - c.ret) * 100:.0f}% — каждая нога "
                       "ниже честной, потери перемножаются.</i>")
    elif c.total_price and c.bets:
        out.append(_verdict(c.ret))
    tip = split_advice(c)
    if tip:
        out += ["", tip]
    if c.warnings:
        out += [""] + ["🔗 " + st.esc(w) for w in c.warnings]
    if c.errors:
        out += [""] + ["⚠️ " + st.esc(e) for e in c.errors]
    out += ["", "<i>Шанс — из честной линии (Pinnacle) и матрицы счёта; "
                "✅ только если кэф выше честного.</i>"]
    return "\n".join(x for x in out if x is not None)


@lru_cache(maxsize=1 << 18)   # расчёт итогов сверяет каждую ставку со всеми матчами дня
def team_score(text: str, name: str) -> float:
    """Насколько текст («Ливерпуль», «Боруссия Дортмунд», «Liverpool») похож на
    команду: 0..1. Русские названия — через ru_names, транслит и корни слов."""
    from difflib import SequenceMatcher
    t = (text or "").lower().replace("ё", "е").strip()
    if not t:
        return 0.0
    r = ru(name).lower().replace("ё", "е")
    if t == r:
        return 1.0
    cyr = not t.isascii()
    lat = tm.translit(t).replace("kh", "h") if cyr else t
    s = tm.similarity(lat, name)
    if cyr:
        s = max(s, SequenceMatcher(None, t, r).ratio())
    words = [w[:5] for w in re.findall(r"\w+", t) if len(w) >= 4]
    if cyr:
        words += [w[:5] for w in re.findall(r"\w+", tm.normalize(lat)) if len(w) >= 4]
    stems = set(_stems(name))
    hit = [w for w in words if w in stems]
    if hit and len(hit) * 2 >= len(words):
        s = max(s, 0.9)
    elif hit:
        s = max(s, 0.8)
    return min(1.0, s)
