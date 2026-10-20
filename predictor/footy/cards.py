"""Карточки ставок в стиле каналов с прогнозами:

    ⚽ Франция. Лига 1
    18 октября 2026 (21:45)
    Труа - Ланс
    П2 1.96

Коротко и понятно; полный разбор — по кнопке «📊 Подробный разбор».
"""

from __future__ import annotations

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


def _ru_best(r: dict):
    """Лучший кэф в российских конторах для строки: (контора, кэф) или None."""
    ru = r.get("ru") or {}
    if not ru:
        return None
    b = max(ru, key=ru.get)
    return b, ru[b]


def _ru_line(r: dict, mp: float) -> str:
    """«Марафон 1.60 ✅ · Пари/Фонбет 1.57» — одинаковые линии в одной записи."""
    ru = r.get("ru") or {}
    by_price: dict = {}
    for b, x in ru.items():
        by_price.setdefault(x, []).append(RU_NAMES.get(b, b))
    return " · ".join("/".join(sorted(ns, key=lambda n: n != "Пари")) + f" {_price(x)}"
                      + (" ✅" if x >= mp else "")
                      for x, ns in sorted(by_price.items(), key=lambda kv: -kv[0]))


def match_card(d: dict) -> str:
    """Короткий прогноз по матчу: шапка + ставки (✅ / 🔎 / ❌).

    Есть линия Пари/Фонбета — ✅ считается по ИХ кэфу (ставить можно только
    там), иначе по лучшему кэфу европейских контор."""
    from .service import market_rows, _agrees, CHEAP, SKILL
    from .alerts import MIN_EV, MIN_PROB
    rows = market_rows(d)
    has_ru = any(r.get("ru") for r in rows)

    def price(r):
        if has_ru:
            x = _ru_best(r)
            return x[1] if x else None
        return r["best"]

    good = [r for r in rows if price(r) and r["prob"] >= MIN_PROB and _agrees(r)
            and r["prob"] * price(r) - 1 >= MIN_EV]
    good.sort(key=lambda r: -(r["prob"] * price(r)))
    good = good[:3 if has_ru else 2]
    shown = {r["label"] for r in good}

    def cheap(r):
        x = price(r)
        return x is not None and x < CHEAP / r["prob"] and r["group"] not in ("corners", "cards")

    def lean(r):
        xs = [x for x in (r["model"], r.get("elo")) if x is not None]
        return (sum(xs) / len(xs) - r["prob"]) * SKILL.get(r["group"], 1.0)

    cands = [r for r in rows if r["label"] not in shown and r["model"] is not None
             and 0.4 <= r["prob"] <= 0.85 and _agrees(r) and not cheap(r)]
    cands.sort(key=lambda r: (-lean(r), -r["prob"]))
    picked, per = [], set()
    for r in cands:
        if r["group"] in ("corners", "cards") and r["group"] in per:
            continue
        per.add(r["group"])
        picked.append(r)
    picked = picked[:3 - len(good)] if good else picked[:3]

    lines = ["🟢 <b>Прогноз footy</b>", ""] + header(d)
    for r in good:
        mp = min_price(r["prob"])
        name = st.esc(bet_name(r["label"], r.get("side")))
        if has_ru:
            b, x = _ru_best(r)
            lines.append(f"<b>{name} {_price(x)}</b> ✅ <i>{RU_NAMES.get(b, b)}</i>")
            lines.append(f"<i>шанс {st.pct(r['prob'])} · брать от {mp:.2f} · {_ru_line(r, mp)}</i>")
        else:
            lines.append(f"<b>{name} {_price(r['best'])}</b> ✅")
            lines.append(f"<i>шанс {st.pct(r['prob'])} · брать от {mp:.2f}</i>")
    for r in picked:
        mp = min_price(r["prob"])
        lines.append(f"<b>{st.esc(bet_name(r['label'], r.get('side')))} от {mp:.2f}</b> 🔎")
        tail = _ru_line(r, mp) if r.get("ru") else "сверь кэф в своей конторе"
        if r.get("ru"):
            tail += " — ниже порога, ждём" if max(r["ru"].values()) < mp else ""
        lines.append(f"<i>шанс {st.pct(r['prob'])} · {tail}</i>")
    if not good and not picked:
        lines.append("<b>Пропуск</b> ❌")
        lines.append("<i>перевеса нет ни в одном исходе</i>")
        if has_ru:   # чего не хватает: ближе всего к порогу
            near = [r for r in rows if _ru_best(r) and 0.4 <= r["prob"] <= 0.9 and _agrees(r)]
            near.sort(key=lambda r: -_ru_best(r)[1] * r["prob"])
            for r in near[:2]:
                b, x = _ru_best(r)
                lines.append(f"<i>ближе всего: {st.esc(bet_name(r['label'], r.get('side')))} — "
                             f"{RU_NAMES.get(b, b)} {_price(x)}, нужно {min_price(r['prob']):.2f}</i>")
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
    legend = "✅ — кэф выше честного" + (" в российской конторе" if has_ru else "") + \
        " · 🔎 — бери, если дадут не ниже"
    lines += ["", f"<i>{legend}</i>"]
    return "\n".join(lines)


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
