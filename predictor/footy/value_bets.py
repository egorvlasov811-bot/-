"""Отдельный контур value betting: поиск валуев по снимкам линий НХЛ/НБА.

Критерии отбора (институциональное ТЗ, Блок 2):
  - EV = (fair * best - 1.0) >= 3%
  - best IS NOT NULL AND best > 1.0
  - только будущие матчи, последний снимок на игру (DISTINCT-фильтр дублей)

Риск-менеджмент:
  - EV > 4%  -> 0.7% банка
  - EV 3–4%  -> 0.5% банка
  - EV < 3%  -> 0.3% банка (высокорисковые андердоги; в find() не попадают)
  - максимум 4 ставки в день; 2 луза подряд -> СТОП на день
  - только одинары, экспрессов нет

Ставки пишутся купонами source='value' в общий архив — рассчитываются
тем же picks.grade (источник-агностичен), в разрезы банка/песочницы
не входят.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

MIN_EV = 0.03
STAKE_TIERS = ((0.04, 0.007), (0.03, 0.005), (0.0, 0.003))   # (порог EV, % банка)
MAX_BETS_DAY = 4
STOP_AFTER_LOSSES = 2
BANK = 20000.0            # база для расчёта % ставки: 0.5% = 100 — минимум контура
SPORTS = {"NHL": ("nhl_lines", "nhl_snapshots"),
          "NBA": ("nba_lines", "nba_snapshots")}


def stake_pct(ev: float) -> float:
    """Доля банка по EV: >4% -> 0.7%, 3–4% -> 0.5%, ниже -> 0.3%."""
    for threshold, pct in STAKE_TIERS:
        if ev >= threshold:
            return pct
    return STAKE_TIERS[-1][1]


def stake_size(ev: float, bank: float = BANK) -> float:
    return round(bank * stake_pct(ev), 2)


def find(db, min_ev: float = MIN_EV, limit: int = 10) -> List[dict]:
    """Валуи на будущие матчи из последних снимков (последний снимок на игру)."""
    out: List[dict] = []
    for league, (l_t, s_t) in SPORTS.items():
        try:
            rows = db.execute(
                f"SELECT DISTINCT s.start, s.home, s.away, l.market, l.side, l.point, "
                f"l.fair, l.best FROM {l_t} l JOIN {s_t} s ON l.snapshot_id = s.id "
                f"WHERE (l.fair * l.best - 1.0) >= ? AND l.best IS NOT NULL AND l.best > 1.0 "
                f"AND s.start >= ? AND s.id IN (SELECT MAX(id) FROM {s_t} GROUP BY game_id) "
                f"ORDER BY (l.fair * l.best - 1.0) DESC LIMIT ?",
                (min_ev, datetime.now(timezone.utc).isoformat(), limit)).fetchall()
        except Exception:
            continue            # таблиц вида спорта нет — пропускаем
        for r in rows:
            ev = r["fair"] * r["best"] - 1.0
            out.append({"league": league, "start": r["start"], "home": r["home"],
                        "away": r["away"], "market": r["market"], "side": r["side"],
                        "point": r["point"], "prob": r["fair"], "odds": r["best"],
                        "ev": ev, "stake_pct": stake_pct(ev)})
    out.sort(key=lambda r: -r["ev"])
    return out


def bet_label(row: dict) -> str:
    """Название ставки как в архиве (для picks.grade и отчётов)."""
    from .dashboard import _sel_label
    return _sel_label(row["market"], row["side"], row["point"], row["home"], row["away"])


def _stopped_today(db, day: str) -> bool:
    """2 луза подряд по расчётам сегодня -> СТОП."""
    rows = db.execute(
        "SELECT result FROM coupons WHERE source='value' AND result IS NOT NULL "
        "AND substr(created_at, 1, 10)=? ORDER BY id DESC LIMIT ?",
        (day, STOP_AFTER_LOSSES)).fetchall()
    return len(rows) == STOP_AFTER_LOSSES and all(r["result"] == 0 for r in rows)


def place_today(db, rows: Optional[List[dict]] = None, bank: float = BANK,
                now: Optional[datetime] = None) -> int:
    """Ставит найденные валуи одинарами с лимитами дня; возвращает число ставок."""
    from . import picks
    now = now or datetime.now(timezone.utc)
    day = now.date().isoformat()
    if _stopped_today(db, day):
        return 0
    n_today = db.execute("SELECT COUNT(*) FROM coupons WHERE source='value' "
                         "AND substr(created_at, 1, 10)=?", (day,)).fetchone()[0]
    left = MAX_BETS_DAY - n_today
    if left <= 0:
        return 0
    placed = 0
    for r in (rows if rows is not None else find(db)):
        if placed >= left:
            break
        bet = bet_label(r)
        if db.execute("SELECT 1 FROM picks WHERE source='value' AND home=? AND away=? "
                      "AND bet=? AND substr(kickoff,1,10)=?",
                      (r["home"], r["away"], bet, r["start"][:10])).fetchone():
            continue                        # уже ставили этот исход
        stake = stake_size(r["ev"], bank)
        if stake < 100:
            continue                        # общий минимум 100
        sport = "hockey" if r["league"] == "NHL" else "basketball"
        cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                         "VALUES (?,?,?,?,?)",
                         (picks._now(), "value", stake, r["odds"], "value"))
        picks.add_pick(db, source="value", coupon_id=cur.lastrowid, sport=sport,
                       home=r["home"], away=r["away"], kickoff=r["start"],
                       bet=bet, prob=r["prob"], price=r["odds"], status="VALUE")
        placed += 1
    db.commit()
    return placed
