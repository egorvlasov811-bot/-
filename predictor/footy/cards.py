"""Карточки ставок в стиле каналов с прогнозами:

    ⚽ Франция. Лига 1
    18 октября 2026 (21:45)
    Труа - Ланс
    П2 1.96

Коротко и понятно; полный разбор — по кнопке «📊 Подробный разбор».
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import List, Optional

from . import style as st
from .ru_names import ru
from .value import min_price

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
SPORT_ICON = {"football": "⚽", "hockey": "🏒", "basketball": "🏀"}


def when(utc: str) -> str:
    """«18 октября 2026 (21:45)» по Москве."""
    try:
        t = datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(st.MSK)
    except (ValueError, AttributeError):
        return ""
    return f"{t.day} {MONTHS[t.month - 1]} {t.year} ({t:%H:%M})"


def league(d: dict) -> str:
    name = d.get("competition_name", "") or ""
    return name.replace(" — ", ". ")


def header(d: dict, sport: str = "football") -> List[str]:
    return [f"{SPORT_ICON.get(sport, '⚽')} {st.esc(league(d))}",
            when(d.get("kickoff", "")),
            f"{st.esc(ru(d['home']))} - {st.esc(ru(d['away']))}"]


def bet_name(label: str, side: Optional[str] = None) -> str:
    """Ярлык рынка -> короткая запись: «ТБ 2.5» -> «ТБ (2.5)», «П1 (Arsenal)» -> «П1»."""
    if re.match(r"^П[12]\b", label):
        return label[:2]
    if label in ("Ничья", "X"):
        return "X"
    m = re.match(r"^(ТБ|ТМ) ([\d.]+)(?: (угл\.|карт\.))?$", label)
    if m:
        kind = {"угл.": "Угловые ", "карт.": "Ж/К "}.get(m.group(3) or "", "")
        return f"{kind}{m.group(1)} ({m.group(2)})"
    m = re.match(r"^ИТБ ([\d.]+)", label)
    if m:
        return f"ИТБ{'1' if side == 'home' else '2' if side == 'away' else ''} ({m.group(1)})"
    if label.startswith("Обе забьют"):
        return "Обе забьют: " + ("да" if label.endswith("да") else "нет")
    return label


def _price(x: Optional[float]) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") if x else ""


RU_NAMES = {"pari": "Пари", "fonbet": "Фонбет", "marathon": "Марафон"}
# где ставит пользователь: вердикт (VALUE/МОЖНО/LEAN, «ниже порога») — только по
# ИХ кэфу и только по линиям, которые у них есть (Ж/К ТБ 4.5 бывает лишь у
# Марафона); остальные конторы — для сравнения
import os as _os
USER_BOOKS = [b.strip() for b in _os.environ.get("FOOTY_USER_BOOKS", "pari,fonbet").split(",")
              if b.strip()]


def _ru_best(r: dict):
    """Лучший кэф в конторах пользователя (Пари/Фонбет): (контора, кэф) или None,
    если такой линии у них нет."""
    ru = {b: x for b, x in (r.get("ru") or {}).items() if b in USER_BOOKS}
    if not ru:
        return None
    b = max(ru, key=ru.get)
    return b, ru[b]


def _ru_line(r: dict, mp: float) -> str:
    """«Пари/Фонбет 1.57 ✅ · Марафон 1.60 (для сравнения)»; линии нет в Пари — так и пишем."""
    ru = r.get("ru") or {}
    by_price: dict = {}
    for b, x in ru.items():
        if b in USER_BOOKS:
            by_price.setdefault(x, []).append(RU_NAMES.get(b, b))
    out = [ "/".join(sorted(ns, key=lambda n: n != "Пари")) + f" {_price(x)}" + (" ✅" if x >= mp else "")
            for x, ns in sorted(by_price.items(), key=lambda kv: -kv[0])]
    if not out and ru:
        out = ["в Пари такой линии нет"]
    other = [f"{RU_NAMES.get(b, b)} {_price(x)}" for b, x in ru.items() if b not in USER_BOOKS]
    if other:
        out.append(" · ".join(other) + " (для сравнения)")
    return " · ".join(out)


def prob_range(r: dict) -> tuple:
    """Шанс диапазоном: шире, когда Elo/модель расходятся с линией; у карточек
    и угловых — не уже ±5 п.п. (рынок слабее, правила подсчёта разные)."""
    p = r["prob"]
    spread = max([abs(x - p) for x in (r.get("model"), r.get("elo")) if x is not None] or [0.0])
    u = min(0.08, max(0.05 if r["group"] in ("corners", "cards") else 0.03, spread / 2))
    return max(0.01, p - u), min(0.99, p + u)


def pct_range(r: dict) -> str:
    lo, hi = prob_range(r)
    return f"{lo * 100:.0f}–{hi * 100:.0f}%"


def rotated(d: dict) -> set:
    """Стороны с ротацией в подтверждённом составе (lineups, за ~час до матча)."""
    lu = d.get("lineups") or {}
    if not lu.get("confirmed"):
        return set()
    return {s for s in ("home", "away") if (lu.get(s) or {}).get("rotation")}


def favors(r: dict) -> Optional[str]:
    """За какую команду ставка: П1/1X/ИТБ хозяев — 'home', П2/X2/ИТБ гостей — 'away'."""
    g, lab = r.get("group"), r.get("label", "")
    if g == "1x2":
        return "home" if lab.startswith("П1") else "away" if lab.startswith("П2") else None
    if g == "dc":
        return {"1X": "home", "X2": "away"}.get(lab)
    if g == "team" and lab.startswith("ИТБ"):
        return r.get("side")
    return None


def combo_favors(code: str) -> Optional[str]:
    head = code.split(" и ")[0]
    return {"П1": "home", "1X": "home", "П2": "away", "X2": "away"}.get(head)


HIST_MIN_N = 30          # столько рассчитанных ставок в сегменте, чтобы ему верить
_HIST = {"t": 0.0, "seg": {}}


def _segments() -> dict:
    """Сегменты обучения банка (рынок × шанс), кэш 10 минут."""
    import os
    import time
    if not os.environ.get("FOOTY_HIST_ADJ", "1"):
        return {}
    if time.time() - _HIST["t"] > 600:
        try:
            from . import picks, vbank
            _HIST["seg"] = vbank.learn(picks.connect())
        except Exception:
            _HIST["seg"] = {}
        _HIST["t"] = time.time()
    return _HIST["seg"]


def hist_prob(r: dict) -> Optional[tuple]:
    """(шанс с поправкой по нашей истории, n) — если в сегменте 30+ ставок и
    поправка заметная (от 3%), иначе None."""
    from .picks import group_of
    from .vbank import bucket
    s = _segments().get(("football", group_of(bet_name(r["label"], r.get("side"))),
                         bucket(r["prob"])))
    if not s or s["n"] < HIST_MIN_N or abs(s["k"] - 1) < 0.03:
        return None
    return min(0.97, r["prob"] * s["k"]), s["n"]


def _hist_txt(r: dict) -> str:
    h = hist_prob(r)
    return f" · по нашей истории {h[0] * 100:.0f}% ({h[1]} ставок)" if h else ""


_BLOCKED: dict = {"t": -1e18, "v": {}}


def _blocked_segments() -> dict:
    """Сегменты «рынок|шанс», которые ежедневный разбор (review) снял с советов."""
    import time
    if not _os.environ.get("FOOTY_REVIEW_BLOCK", "1"):
        return {}
    if time.time() - _BLOCKED["t"] > 300:
        try:
            from . import picks, review
            _BLOCKED["v"] = review.blocked(picks.connect())
        except Exception:
            _BLOCKED["v"] = {}
        _BLOCKED["t"] = time.time()
    return _BLOCKED["v"]


def _seg_blocked(r: dict) -> bool:
    b = _blocked_segments()
    if not b:
        return False
    from .picks import group_of
    from .review import _bucket
    k = _bucket(r["prob"])
    return bool(k) and f"{group_of(bet_name(r['label'], r.get('side')))}|{k}" in b


# Какие рынки футбола вообще советуем (итоги ~1700 ставок к 29.10): исходы
# −44%, «обе забьют» −40%, инд. тоталы −9%, тоталы +8%, шанс 75%+ — 19 из 19,
# шанс 55–65% −22%. Порог — шанс, ниже которого рынок не советуем ни в каком статусе.
MARKET_MIN = {"1x2": 0.75, "dc": 0.75, "btts": 0.70, "team": 0.75, "goals": 0.65}


def market_ok(r: dict, status: str = "") -> bool:
    """Рынок проходит правила: шанс не ниже порога рынка; карточки — только по
    честной цене и выше (VALUE / LEAN «ждём от»), угловые 🟡 — не ниже честной."""
    g = r.get("group")
    if r["prob"] < MARKET_MIN.get(g, 0.0):
        return False
    if g == "cards" and status == "PLAY":
        return False
    return True


def card_picks(d: dict) -> dict:
    """Что советует карточка матча: VALUE (кэф не ниже порога), LEAN (склоняюсь,
    нужен кэф от …), иначе PASS. Есть линия Пари/Фонбета/Марафона — VALUE
    считается по ИХ кэфу (ставить можно только там)."""
    from .service import market_rows, _agrees, CHEAP, SKILL
    from .alerts import MIN_EV, MIN_PROB
    rows = market_rows(d)
    has_ru = any(_ru_best(r) for r in rows)
    # ротация у команды (состав за час до матча) — ставки за неё не советуем
    rot = rotated(d)
    blocked = [r for r in rows if favors(r) in rot] if rot else []
    rows = [r for r in rows if favors(r) not in rot] if rot else rows
    # сегменты, которые по разбору стабильно сливают, — не советуем (видны в полном разборе)
    seg_off = [r for r in rows if _seg_blocked(r)]
    if seg_off:
        rows = [r for r in rows if r not in seg_off]

    def price(r):
        if has_ru:
            x = _ru_best(r)
            return x[1] if x else None
        return r["best"]

    def is_prop(r):
        return r["group"] in ("corners", "cards")

    # карточки/угловые — слабый рынок с поправкой на правила подсчёта: им нужен
    # перевес побольше и не больше одной ставки; основные рынки — первыми
    good = [r for r in rows if price(r) and r["prob"] >= MIN_PROB and _agrees(r)
            and market_ok(r, "VALUE")
            and r["prob"] * price(r) - 1 >= (PROP_MIN_EV if is_prop(r) else MIN_EV)
            and (not is_prop(r) or r["prob"] >= PROP_MIN_PROB)
            # по нашей истории в этом сегменте ставка в минусе — не VALUE
            and (hist_prob(r) is None or hist_prob(r)[0] * price(r) >= 1.0)]
    good.sort(key=lambda r: (is_prop(r), -(r["prob"] * price(r))))
    props_ok = [r for r in good if is_prop(r)][:1]
    good = ([r for r in good if not is_prop(r)] + props_ok)[:3 if has_ru else 2]
    shown = {r["label"] for r in good}
    # 🟡 МОЖНО: в Пари кэф всегда ниже честного на её маржу — если всё равно
    # ставишь, вот исходы, где потеря не больше 2% (шанс ≥ 55%, линия и вторые
    # мнения не спорят, история сегмента не в минусе). Только одинаром.
    play = []
    if has_ru:
        # угловые — единственный доп. рынок, где LEAN по цене Пари был в плюсе
        # (31 ставка: 55% при ожидании 48%, +5%); карточки — только от порога
        play = [r for r in rows if (not is_prop(r) or r["group"] == "corners")
                and r["label"] not in shown and price(r) and market_ok(r, "PLAY")
                # угловые 🟡 — только по честной цене (плюс был там, ниже — минус)
                and (r["group"] != "corners" or r["prob"] * price(r) >= 1.0)
                and PLAY_PROB <= r["prob"] <= 0.9 and _agrees(r)
                and r["prob"] * price(r) - 1 >= PLAY_EV
                and (hist_prob(r) is None or hist_prob(r)[0] * price(r) >= 1 + PLAY_EV)]
        play.sort(key=lambda r: -(r["prob"] * price(r)))
        play = play[:max(0, 3 - len(good))][:2]
        shown |= {r["label"] for r in play}

    def cheap(r):
        x = price(r)
        return x is not None and x < CHEAP / r["prob"] and r["group"] not in ("corners", "cards")

    def lean(r):
        xs = [x for x in (r["model"], r.get("elo")) if x is not None]
        return (sum(xs) / len(xs) - r["prob"]) * SKILL.get(r["group"], 1.0)

    cands = [r for r in rows if r["label"] not in shown and r["model"] is not None
             and market_ok(r, "LEAN")
             and LEAN_MIN_PROB <= r["prob"] <= 0.85 and _agrees(r) and not cheap(r)
             and (r["group"] not in ("1x2", "dc") or r["prob"] >= LEAN_OUTCOME_MIN)
             and (not has_ru or _ru_best(r))]     # линии нет в Пари — не предлагаем
    cands.sort(key=lambda r: (-lean(r), -r["prob"]))
    picked, per = [], set()
    for r in cands:
        if r["group"] in ("corners", "cards") and r["group"] in per:
            continue
        per.add(r["group"])
        picked.append(r)
    picked = picked[:max(0, 3 - len(good) - len(play))]

    def item(r, status):
        lo, hi = prob_range(r)
        b = _ru_best(r) if has_ru else None
        return {"bet": bet_name(r["label"], r.get("side")), "prob": r["prob"], "lo": lo,
                "hi": hi, "need": min_price(r["prob"]), "status": status, "row": r,
                "price": b[1] if b else (None if has_ru else r["best"]),
                "book": b[0] if b else ("" if has_ru else (r.get("book") or ""))}
    # рекомендуемый исход: основной рынок с шансом от 55%, где контора режет
    # меньше всего (даже если перевеса нет — честно показываем потерю)
    main = [r for r in rows if not is_prop(r) and 0.55 <= r["prob"] <= 0.93 and price(r)]
    rec = max(main, key=lambda r: (round(r["prob"] * price(r), 3), r["prob"])) if main else None
    # самый вероятный разумный исход (без «железа» дороже 1.14)
    likely_c = [r for r in rows if not is_prop(r) and 0.6 <= r["prob"] <= 0.88]
    likely = max(likely_c, key=lambda r: r["prob"]) if likely_c else None
    lab = [c for c in _combos(d) if combo_favors(c["bet"]) not in rot]
    return {"rows": rows, "has_ru": has_ru, "price": price, "cheap": cheap, "recommended": rec,
            "likely": likely,
            # комбо в советах выключены (COMBOS_ON): шанс верный, но цены только Марафона
            "combos": lab if COMBOS_ON else [], "combos_lab": lab,
            "combos_all": [c for c in _combos_all(d) if combo_favors(c["bet"]) not in rot],
            "blocked": blocked, "rotated": rot,
            "picks": [item(r, "VALUE") for r in good] + [item(r, "PLAY") for r in play]
            + [item(r, "LEAN") for r in picked]}


PROP_MIN_EV = 0.05
PLAY_EV = -0.02       # 🟡 МОЖНО: потеря не больше маржи Пари
PLAY_PROB = 0.55
# архив LEAN 20–24.10 (92 рассчитанных): ниже 55% — 49% при ожидании 48%, шанс честный
LEAN_MIN_PROB = 0.40
# исходы (1X2/двойной шанс) в LEAN ниже 65% заходили 2 из 8 — только от 65%
LEAN_OUTCOME_MIN = 0.65


# Комбо «исход + тотал» в советах. Шансы считаются по общей матрице счёта и на
# архиве точные (144 зашло при 143.9 ожидаемых, 221 комбо), но в минус (−11% на
# 114 с ценой): Пари свои комбо не отдаёт расшифрованными, цена — только
# Марафона, и маржа в комбо выше. Включать (FOOTY_COMBOS=1) — когда будет цена Пари.
COMBOS_ON = os.environ.get("FOOTY_COMBOS", "") == "1"


def _combos(d: dict) -> list:
    from .combos import suggest
    try:
        return suggest(d)
    except Exception:       # комбо — дополнение, карточка без него всё равно нужна
        return []


def _combos_all(d: dict) -> list:
    from .combos import candidates
    try:
        return candidates(d) if d.get("lambda") and d.get("1x2") else []
    except Exception:
        return []
# хвосты карточек (ЖК ТМ 2.5 по 2.6–3.2) — линия там достроена, а не дана
# Pinnacle; 22.10 такие «VALUE» с шансом < 45% зашли 2 из 7. Только от 50%.
PROP_MIN_PROB = 0.50


def consensus(r: dict) -> float:
    """Оценка footy: линия с весом Elo и модели (веса — по журналу, weights.py;
    пока данных мало, вторые мнения лишь чуть сдвигают линию)."""
    from .weights import current
    w = current()       # подбираются по журналу (weights.py), исходно 0.8/0.1/0.1
    xs = [(x, w[k]) for k, x in (("elo", r.get("elo")), ("model", r.get("model"))) if x is not None]
    wl = w["line"]
    tot = wl + sum(v for _, v in xs)
    return (wl * r["prob"] + sum(x * v for x, v in xs)) / tot


def overview(d: dict) -> List[str]:
    """Расклад матча: исход, голы, вторые мнения, каперы."""
    p = d["1x2"]
    out = [f"📊 П1 {p['home'] * 100:.0f}% · X {p['draw'] * 100:.0f}% · П2 {p['away'] * 100:.0f}%"
           + (" <i>(линия)</i>" if d.get("basis") == "market" else "")]
    e, m = d.get("elo_1x2") or {}, d.get("model_1x2") or {}
    alt = []
    if e:
        alt.append(f"Elo {e['home'] * 100:.0f}/{e['draw'] * 100:.0f}/{e['away'] * 100:.0f}")
    known = ((d.get("sources") or {}).get("ratings_known")) or {}
    if m and (not known or (known.get("home") and known.get("away"))):
        alt.append(f"модель {m['home'] * 100:.0f}/{m['draw'] * 100:.0f}/{m['away'] * 100:.0f}")
    if alt:
        out.append("<i>" + " · ".join(alt) + "</i>")
    t = (d.get("totals") or {}).get("2.5") or {}
    lam = d.get("lambda") or {}
    g = []
    if t:
        g.append(f"ТБ 2.5 {t['over'] * 100:.0f}%")
    if d.get("btts"):
        g.append(f"обе забьют {d['btts']['yes'] * 100:.0f}%")
    if lam:
        g.append(f"ждём {lam['home']:.1f} : {lam['away']:.1f}")
    if g:
        out.append("⚽ " + " · ".join(g))
    fm = d.get("recent_form") or {}
    parts = []
    for side in ("home", "away"):
        f = fm.get(side)
        if f:
            parts.append(f"{st.esc(ru(d[side]))} {f['marks']} "
                         f"(голы {f['gf10']:.1f}:{f['ga10']:.1f} за {f['n10']})")
    if parts:
        out.append("📈 Форма в чемпионате: " + " · ".join(parts))
    for t in (d.get("manual_tips") or [])[:3]:
        out.append(f"📝 Капер {st.esc(t['profile'])}: {st.esc(t['bet'])}"
                   + (f" {t['price']:g}" if t.get("price") else ""))
    for tip in (d.get("tips") or [])[:2]:
        out.append(f"👥 Каперы: {tip['for']} за «{st.esc(tip['label'])}»"
                   + (f", {tip['against']} против" if tip.get("against") else ""))
    return out


def _move(r: dict, book: str) -> str:
    """«(утром 1.60)» — если кэф конторы сдвинулся с первого снимка."""
    x0 = (r.get("ru_open") or {}).get(book)
    x = (r.get("ru") or {}).get(book)
    if not x0 or not x or abs(x - x0) < 0.015:
        return ""
    return f" {'⬆️' if x > x0 else '⬇️'} было {_price(x0)}"


def _stake_line(p: float, price) -> List[str]:
    """«сколько ставить» по Келли, если задан банк (/bankroll)."""
    try:
        from . import picks, review, theory
        bank, _ = review.get_bankroll(picks.connect())
        st = theory.kelly_stake(p, price, bank)
    except Exception:
        return []
    return [f"<i>💰 ставка ~{st[0]:g}₽ ({st[1]})</i>"] if st else []


def match_card(d: dict) -> str:
    """Короткий прогноз по матчу: шапка + ставки со статусом VALUE / LEAN / PASS."""
    cp = card_picks(d)
    rows, has_ru, price, cheap = cp["rows"], cp["has_ru"], cp["price"], cp["cheap"]
    good = [p for p in cp["picks"] if p["status"] == "VALUE"]
    picked = [p for p in cp["picks"] if p["status"] == "LEAN"]
    play = [p for p in cp["picks"] if p["status"] == "PLAY"]
    shown = {p["row"]["label"] for p in good + play}

    lines = ["🟢 <b>Прогноз footy</b>", ""] + header(d) + overview(d)
    try:   # теория игр: усталость, ротация перед еврокубком — только флаги
        from . import motivation
        ml = motivation.lines(motivation.flags(d))
        if ml:
            lines += [""] + ml
    except Exception as e:
        print(f"motivation: {e}")
    def outcome_lines(icon, title, r):
        x = price(r)
        b = _ru_best(r) if has_ru else None
        where = f" · {RU_NAMES.get(b[0], b[0])} {_price(b[1])}" if b else (
            f" · лучший {_price(x)}" if x else "")
        ok = x is not None and x >= min_price(r["prob"])
        loss = f" ({(r['prob'] * x - 1) * 100:+.0f}%)" if x and not ok else ""
        return [f"{icon} <b>{title}: {st.esc(bet_name(r['label'], r.get('side')))}</b>"
                + (" ✅" if ok else ""),
                f"<i>шанс {pct_range(r)} · оценка footy {consensus(r) * 100:.0f}%{_hist_txt(r)} · "
                f"брать от {min_price(r['prob']):.2f}{where}{loss}</i>"]
    rec, likely = cp.get("recommended"), cp.get("likely")
    if likely is not None or rec is not None:
        lines.append("")
    if likely is not None:
        lines += outcome_lines("🎯", "Самый вероятный", likely)
    if rec is not None and (likely is None or rec["label"] != likely["label"]):
        lines += outcome_lines("💡", "Ближе всего к честной цене", rec)
    from .combos import lines as combo_lines
    cl = combo_lines(d, cp.get("combos") or [])
    if cl:
        lines += [""] + cl
    if good or picked or play:
        lines.append("")
    for p in good:
        r, mp = p["row"], p["need"]
        name = st.esc(p["bet"])
        if has_ru:
            b, x = _ru_best(r)
            lines.append(f"✅ <b>VALUE · {name} {_price(x)}</b> <i>{RU_NAMES.get(b, b)}</i>"
                         + _move(r, b))
            lines.append(f"<i>шанс {pct_range(r)}{_hist_txt(r)} · брать от {mp:.2f} · "
                         f"{_ru_line(r, mp)}</i>")
            lines += _stake_line(r["prob"], x)
        else:
            lines.append(f"✅ <b>VALUE · {name} {_price(r['best'])}</b>")
            lines.append(f"<i>шанс {pct_range(r)} · брать от {mp:.2f}</i>")
    for p in play:
        r, mp = p["row"], p["need"]
        b, x = _ru_best(r)
        lines.append(f"🟡 <b>МОЖНО · {st.esc(p['bet'])} {_price(x)}</b> <i>{RU_NAMES.get(b, b)}</i>"
                     + _move(r, b))
        lines.append(f"<i>шанс {pct_range(r)}{_hist_txt(r)} · честно от {mp:.2f} · "
                     f"{(r['prob'] * x - 1) * 100:+.0f}% — маржа конторы, только одинаром</i>")
        lines += _stake_line(r["prob"], x)
    for p in picked:
        r, mp = p["row"], p["need"]
        lines.append(f"🔎 <b>LEAN · {st.esc(p['bet'])} от {mp:.2f}</b>")
        tail = _ru_line(r, mp) if r.get("ru") else "сверь кэф в своей конторе"
        b = _ru_best(r)
        if b:
            tail += " — ниже порога, ждём" if b[1] < mp else " — ✅ бери"
        lines.append(f"<i>шанс {pct_range(r)}{_hist_txt(r)} · {tail}</i>")
    if not good and not picked and not play:
        lines.append("❌ <b>PASS</b>")
        lines.append("<i>перевеса нет ни в одном исходе</i>")
        if has_ru:   # чего не хватает: ближе всего к порогу
            seen = {x["label"] for x in (rec, likely) if x is not None}
            near = [r for r in rows if _ru_best(r) and 0.4 <= r["prob"] <= 0.9 and _agrees_row(r)
                    and r["label"] not in seen]
            near.sort(key=lambda r: -_ru_best(r)[1] * r["prob"])
            for r in near[:2]:
                b, x = _ru_best(r)
                lines.append(f"<i>ближе всего: {st.esc(bet_name(r['label'], r.get('side')))} — "
                             f"{RU_NAMES.get(b, b)} {_price(x)}, нужно {min_price(r['prob']):.2f}</i>")
    shown |= {x["label"] for x in (rec, likely) if x is not None}
    bad = [r for r in rows if 0.55 <= r["prob"] <= 0.9 and cheap(r) and r["label"] not in shown]
    if bad:
        r = max(bad, key=lambda r: r["prob"])
        where = ""
        if has_ru and _ru_best(r):
            b, _ = _ru_best(r)
            where = f" в {RU_NAMES.get(b, b)}"
        lines += ["", f"❌ Не брать: {st.esc(bet_name(r['label'], r.get('side')))} "
                      f"{_price(price(r))}{where} — кэф занижен"]
    lu = d.get("lineups") or {}
    rot = [ru(d[s]) for s in ("home", "away") if (lu.get(s) or {}).get("rotation")]
    if rot:
        lines.append(f"🔄 Ротация: {st.esc(', '.join(rot))}")
        bl = sorted(cp.get("blocked") or [], key=lambda r: -r["prob"])[:2]
        if bl:
            lines.append("❌ Не брать: " + ", ".join(st.esc(bet_name(r["label"], r.get("side")))
                                                    for r in bl)
                         + " — в старте нет основы, линия могла не успеть")
    legend = ("(+N%/−N%) — сколько ставка даёт или теряет в среднем по этому кэфу · "
              "VALUE — кэф выше честного" + (" в российской конторе" if has_ru else "")
              + (" · МОЖНО — ниже честного не больше чем на 2% (маржа)" if play else "")
              + " · LEAN — склоняюсь, бери, если дадут не ниже порога · PASS — пропуск")
    lines += ["", f"<i>{legend}</i>"]
    return "\n".join(lines)


def _agrees_row(r: dict) -> bool:
    from .service import _agrees
    return _agrees(r)


def pick_card(p, mark: str = "✅") -> List[str]:
    """Карточка ставки из подборки дня (digest.Pick)."""
    d = {"home": p.match.split(" — ")[0], "away": p.match.split(" — ")[-1],
         "kickoff": p.kickoff, "competition_name": getattr(p, "competition_name", "")}
    head = header(d)
    if not d["competition_name"]:
        head = head[1:]
    line = f"<b>{st.esc(bet_name(p.selection))} {_price(p.price)}</b> {mark}"
    note = f"<i>шанс {p.prob * 100:.0f}% · брать от {min_price(p.prob):.2f}</i>"
    return head + [line, note]
