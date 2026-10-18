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


def match_card(d: dict) -> str:
    """Короткий прогноз по матчу: шапка + ставки (✅ / 🔎 / ❌)."""
    from .service import market_rows, _agrees, CHEAP, SKILL
    from .alerts import MIN_EV, MIN_PROB
    rows = market_rows(d)
    good = [r for r in rows if r["best"] and r["prob"] >= MIN_PROB and _agrees(r)
            and r["prob"] * r["best"] - 1 >= MIN_EV]
    good.sort(key=lambda r: -(r["prob"] * r["best"]))
    good = good[:2]
    shown = {r["label"] for r in good}

    def cheap(r):
        return r["best"] is not None and r["best"] < CHEAP / r["prob"] \
            and r["group"] not in ("corners", "cards")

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
        lines.append(f"<b>{st.esc(bet_name(r['label'], r.get('side')))} {_price(r['best'])}</b> ✅")
        lines.append(f"<i>шанс {st.pct(r['prob'])} · брать от {min_price(r['prob']):.2f}</i>")
    for r in picked:
        lines.append(f"<b>{st.esc(bet_name(r['label'], r.get('side')))} от "
                     f"{min_price(r['prob']):.2f}</b> 🔎")
        lines.append(f"<i>шанс {st.pct(r['prob'])} · сверь кэф в своей конторе</i>")
    if not good and not picked:
        lines.append("<b>Пропуск</b> ❌")
        lines.append("<i>перевеса нет ни в одном исходе</i>")
    bad = [r for r in rows if 0.55 <= r["prob"] <= 0.9 and cheap(r) and r["label"] not in shown]
    if bad:
        r = max(bad, key=lambda r: r["prob"])
        lines += ["", f"❌ Не брать: {st.esc(bet_name(r['label'], r.get('side')))} "
                      f"{_price(r['best'])} — кэф занижен"]
    lu = d.get("lineups") or {}
    rot = [ru(d[s]) for s in ("home", "away") if (lu.get(s) or {}).get("rotation")]
    if rot:
        lines.append(f"🔄 Ротация: {st.esc(', '.join(rot))}")
    lines += ["", "<i>✅ — кэф выше честного · 🔎 — бери, если дадут не ниже</i>"]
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
