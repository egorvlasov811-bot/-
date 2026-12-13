"""Импорт текстовой выгрузки ТГ-бота (прогнозы, советы, итоги) в архив picks.

Распознаётся:
  * утренние архивы: «✅ HOME — AWAY (2:5): ставка @ кэф · NN% [СТАТУС]» (NN% и
    статус — в выгрузках с ноября; без них — шанс ищется по подборкам /today
    и алертам «✅ … — шанс ≈NN%»);
  * экспрессы: «❌ Экспресс «имя» @ 2.00: ✅ нога, ❌ нога» (все ✅ — выигрыш,
    есть ❌ — проигрыш, есть ⏳ — в ожидании, не импортируется итог);
  * списки «Мои советы / Твои ставки (ноги)» — source footy/user, НХЛ по
    названиям клубов (RU/EN);
  * предматчевые блоки «🏒 Перед матчем / Вратари подтверждены / ⚽ Составы
    вышли»: «• бот: ставка» + «Пари кэф · шанс NN% … → вердикт» — советы без
    итога; когда утренний архив приносит итог по той же ставке, результат
    дописывается в существующую запись (а не дублируется).

Даты — по ближайшим якорям «на 18.10» / «(08.11 19:15 МСК)» / «19 октября»,
год фиксирован ниже; день приблизительный — для статистики по месяцу достаточно.

Использование: python -m footy import-archive <файл.txt> [--dry-run]
Повторный импорт того же текста безопасен.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

YEAR = 2026

NHL_TEAMS = ("Эдмонтон", "Каролина", "Сиэтл", "Юта", "Питтсбург", "Флорида", "Вегас",
             "Калгари", "Детройт", "Вашингтон", "Баффало", "Сент-Луис", "Миннесота",
             "Торонто", "Монреаль", "Нэшвилл", "Коламбус", "Нью-Джерси", "Айлендерс",
             "Рейнджерс", "Бостон", "Тампа", "Оттава", "Филадельфия", "Анахайм",
             "Лос-Анджелес", "Сан-Хосе", "Чикаго", "Даллас", "Колорадо", "Виннипег",
             "Edmonton", "Carolina", "Seattle", "Pittsburgh", "Florida", "Vegas",
             "Calgary", "Detroit", "Washington", "Buffalo", "St. Louis", "Minnesota",
             "Toronto", "Montreal", "Nashville", "Columbus", "New Jersey", "Islanders",
             "Rangers", "Boston", "Tampa", "Ottawa", "Philadelphia", "Anaheim",
             "Angeles", "Jose", "Chicago", "Dallas", "Colorado", "Winnipeg",
             "Hurricanes", "Blackhawks", "Avalanche", "Lightning", "Predators",
             "Flyers", "Flames", "Canucks", "Sharks", "Penguins", "Sabres",
             "Panthers", "Oilers", "Devils", "Maple", "Jets", "Wild", "Utah",
             "Kraken", "Senators", "Ducks", "Kings", "Stars")

RESULT = {"✅": 1.0, "❌": 0.0, "↩": 0.5, "⏳": None}
MONTHS = {"октября": 10, "ноября": 11, "декабря": 12}

RE_SETTLED = re.compile(
    r"^([✅❌⏳↩])\ufe0f?\s*(?:🔔 )?(.+?) — (.+?)(?: \((\d+):(\d+)\))?: (.+?)"
    r"(?: @ ([\d.]+))?(?: · (\d+)%)?(?: \[(.+?)\])?$")
RE_EXPRESS = re.compile(r"^[✅❌⏳] Экспресс «(.+?)» @ ([\d.]+): (.+)$")
RE_DATE = re.compile(r"(?:Ставки на |на |• )(\d{1,2})[./](\d{1,2})")
RE_DATE_MD = re.compile(r"\((\d{1,2})\.(\d{1,2})\s+\d{2}:\d{2}")
RE_DATE_NAME = re.compile(r"на (\d{1,2}) (октября|ноября|декабря)")
RE_TODAY_MATCH = re.compile(r"^[•\d]\S*?\s+\d{1,2}:\d{2} (.+?) — (.+?)$")
RE_ALERT_MATCH = re.compile(r"^⏰ \d{1,2}:\d{2} (.+?) — (.+?) \(")
RE_PREMATCH_MATCH = re.compile(r"^[🏒⚽] (?:Перед матчем|Вратари подтверждены|Составы вышли): (.+?) — (.+?)(?: \(через.*\))?$")
RE_TODAY_PICK = re.compile(r"^👉 (.+?) @ ([\d.]+)")
RE_ALERT_PICK = re.compile(r"^✅ (.+?) @ ([\d.]+)(?: в .+?)? \(средний [\d.]+\) — шанс ≈(\d+)%")
RE_PROB_LINE = re.compile(r"шанс ≈?(\d+)%")
RE_BOT_LINE = re.compile(r"^• бот: (.+)$")
RE_BOT_PRICE = re.compile(r"^Пари ([\d.]+)(?: \(было [\d.]+\))? · шанс (\d+)% · [+-][\d.]+% → (.+)$")

VERDICT_STATUS = ("VALUE", "PLAY", "LEAN")   # «✅ ставь», «🟡 можно», «❌ не ставь»


@dataclass
class Rec:
    source: str
    sport: str
    home: str
    away: str
    bet: str
    price: Optional[float]
    result: Optional[float]
    status: str
    prob: Optional[float]
    day: Optional[int]
    month: Optional[int]
    note: str = "tg-import"


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-zа-я]+", "", (s or "").lower())


def _sport(home: str, away: str) -> str:
    text = f"{home} {away}"
    return "hockey" if any(t in text for t in NHL_TEAMS) else "football"


def parse(text: str) -> List[Rec]:
    recs: List[Rec] = []
    probs: Dict[Tuple[str, str], float] = {}
    section: Optional[str] = None
    day: Optional[int] = None
    month: Optional[int] = None
    cur_match: Optional[Tuple[str, str]] = None
    pending: Optional[Tuple[str, str, str]] = None     # (home, away, bet) -> ждём шанс
    pending_bot: Optional[Tuple[str, str, str]] = None  # предматчевый «бот: …»

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = RE_DATE.search(line) or RE_DATE_MD.search(line)
        if m:
            day, month = int(m.group(1)), int(m.group(2))
            continue
        m = RE_DATE_NAME.search(line)
        if m:
            day, month = int(m.group(1)), MONTHS[m.group(2)]
            continue
        if "Мои советы:" in line:
            section, cur_match, pending, pending_bot = "footy", None, None, None
            continue
        if "Твои ставки" in line:
            section, cur_match, pending, pending_bot = "user", None, None, None
            continue
        if line.startswith("☀️") or line.startswith("Ставки на сегодня"):
            section = None
            continue

        # --- матч в фокусе (подборки, алерты, предматчевые блоки) ---
        m = (RE_TODAY_MATCH.match(line) or RE_ALERT_MATCH.match(line)
             or RE_PREMATCH_MATCH.match(line))
        if m:
            cur_match = (m.group(1), m.group(2))
            pending, pending_bot = None, None
            continue

        # --- вероятности из подборок /today ---
        m = RE_TODAY_PICK.match(line)
        if m and cur_match:
            pending = (cur_match[0], cur_match[1], m.group(1))
            continue
        m = RE_PROB_LINE.search(line)
        if m and pending:
            probs.setdefault((_norm(pending[0]), _norm(pending[1])), float(m.group(1)) / 100)
            pending = None
            continue
        m = RE_ALERT_PICK.match(line)
        if m and cur_match:
            probs.setdefault((_norm(cur_match[0]), _norm(cur_match[1])), float(m.group(3)) / 100)
            continue

        # --- предматчевые советы «бот:» ---
        m = RE_BOT_LINE.match(line)
        if m and cur_match:
            pending_bot = (cur_match[0], cur_match[1], m.group(1).split(" — ")[0])
            continue
        m = RE_BOT_PRICE.match(line)
        if m and pending_bot:
            price, prob, verdict = float(m.group(1)), int(m.group(2)) / 100, m.group(3)
            status = VERDICT_STATUS[0] if verdict.startswith("✅") else \
                     VERDICT_STATUS[1] if verdict.startswith("🟡") else VERDICT_STATUS[2]
            home, away, bet = pending_bot
            recs.append(Rec("footy", _sport(home, away), home, away, bet, price,
                            None, status, prob, day, month, "tg-import · предматч"))
            pending_bot = None
            continue

        # --- рассчитанные ставки ---
        m = RE_EXPRESS.match(line)
        if m:
            name, price, legs_s = m.groups()
            if "❌" in legs_s:
                result: Optional[float] = 0.0
            elif "⏳" in legs_s:
                result = None
            else:
                result = 1.0
            recs.append(Rec("footy", "football", "", "", f"Экспресс «{name}»",
                            float(price), result, "COMBO", None, day, month,
                            f"tg-import · {legs_s}"))
            continue
        m = RE_SETTLED.match(line)
        if m:
            mark, home, away, hg, ag, bet, price, prob, tag = m.groups()
            if len(home) < 3 or len(away) < 3:
                continue
            src = section or "footy"
            bare = mark
            res = RESULT.get(bare) if bare in RESULT else RESULT.get(bare + "\ufe0f")
            recs.append(Rec(src, _sport(home, away), home, away, bet,
                            float(price) if price else None, res, tag or "",
                            float(prob) / 100 if prob else None, day, month))
            continue

    for r in recs:
        if r.prob is None:
            r.prob = probs.get((_norm(r.home), _norm(r.away)))
    return recs


def _ko(r: Rec) -> str:
    return f"{YEAR}-{r.month or 10:02d}-{r.day:02d}T00:00:00Z" if r.day else ""


def to_db(db, recs: List[Rec]) -> Tuple[int, int]:
    """Влив в picks: (добавлено, итогов проставлено). Итог дописывается и в
    существующую запись (предматчевый совет + утренний архив = одна запись)."""
    from . import picks
    added = graded = 0
    for r in recs:
        ko = _ko(r)
        pid = None
        if r.source == "footy":
            pid = picks.add_pick(db, source=r.source, sport=r.sport, home=r.home,
                                 away=r.away, kickoff=ko, bet=r.bet, prob=r.prob,
                                 price=r.price, status=r.status, note=r.note)
        else:
            dup = db.execute("SELECT id FROM picks WHERE source=? AND home=? AND away=? "
                             "AND bet=? AND substr(kickoff,1,10)=substr(?,1,10) LIMIT 1",
                             (r.source, r.home, r.away, r.bet, ko)).fetchone()
            if dup:
                row = db.execute("SELECT result, prob, price FROM picks WHERE id=?",
                                 (dup["id"],)).fetchone()
                if r.result is not None and row["result"] is None:
                    db.execute("UPDATE picks SET result=?, settled_at=? WHERE id=?",
                               (r.result, picks._now(), dup["id"]))
                    graded += 1
                continue
            pid = picks.add_pick(db, source=r.source, sport=r.sport, home=r.home,
                                 away=r.away, kickoff=ko, bet=r.bet,
                                 prob=r.prob, price=r.price, status=r.status, note=r.note)
        if pid:
            added += 1
            if r.result is not None:
                db.execute("UPDATE picks SET result=?, settled_at=? WHERE id=?",
                           (r.result, picks._now(), pid))
                graded += 1
            continue
        # дубль (уникальный индекс): дописать итог/шанс в существующую запись
        row = db.execute(
            "SELECT id, result, prob, price FROM picks WHERE source=? AND home=? "
            "AND away=? AND bet=? AND substr(kickoff,1,10)=substr(?,1,10) LIMIT 1",
            (r.source, r.home, r.away, r.bet, ko)).fetchone()
        if row:
            upd = []
            args = []
            if r.result is not None and row["result"] is None:
                upd += ["result=?", "settled_at=?"]
                args += [r.result, picks._now()]
            if r.prob is not None and row["prob"] is None:
                upd.append("prob=?")
                args.append(r.prob)
            if r.price is not None and row["price"] is None:
                upd.append("price=?")
                args.append(r.price)
            if upd:
                db.execute(f"UPDATE picks SET {', '.join(upd)} WHERE id=?", args + [row["id"]])
                if any(u.startswith("result") for u in upd):
                    graded += 1
    db.commit()
    return added, graded
