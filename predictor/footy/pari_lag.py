"""Lag-сигналы: Pinnacle сдвинулась, Пари/Фонбет ещё нет.

Сравниваем соседние снимки одного исхода с интервалом 15–120 минут;
на стыке фикс 21:00 МСК → почасовой динамик окно расширено до 180 минут
(срабатывания расширенного окна логируются в logs/pari_lag.log).
Сдвиг измеряется по честному кэфу Pinnacle (1/fair после vig-removal —
сырые кэфы Pinnacle в снимках не хранятся, честный кэф повторяет её линию
без маржи). Сигнал: |Δкэф| ≥ MIN_ODDS_SHIFT (0.02), цена Пари прежняя
(±PRICE_EPS), итоговый EV по свежему шансу ≥ MIN_EV. Окно матча:
now − 5 мин <= start <= now + 24 ч (прематч + первые 5 минут после старта —
сигнал ещё свежий); начавшиеся 5 мин…2 ч назад матчи со свежей лаг-парой
отдаёт started() — серые некликабельные строки «Матч идёт» без кэфов/EV
(сигнал скрыт). Пометка свежести: «начался N мин назад» / «старт через …».
Для карточек, дашборда и утреннего отчёта — не автоставка.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

MIN_ODDS_SHIFT = 0.02        # кэф Pinnacle (честный, 1/fair)
MIN_EV = 0.005
PRICE_EPS = 0.005
MIN_GAP_MIN = 15             # окно интервала между снимками
MAX_GAP_MIN = 120            # обычное окно (динамик-динамик)
JUNCTION_MAX_GAP_MIN = 180   # стык фикс 21:00 МСК → динамик (логируется)
FIXED_MSK_HOUR = 21          # плановый фикс-снимок (ai.footy.line-snapshot-fixed)
FIXED_TOL_MIN = 30           # «близко к 21:00 МСК»
MSK = timezone(timedelta(hours=3))

LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "pari_lag.log")
logger = logging.getLogger("pari_lag")


def _log() -> None:
    if not logger.handlers:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        h = logging.FileHandler(LOG, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(h)
        logger.setLevel(logging.INFO)

TABLES = {"hockey": ("nhl_snapshots", "nhl_lines"),
          "basketball": ("nba_snapshots", "nba_lines"),
          "khl": ("khl_snapshots", "khl_lines")}


def _pairs(rows):
    """Соседние снимки одного исхода: (старый, новый)."""
    by: Dict[tuple, list] = {}
    for r in rows:
        by.setdefault((r["game_id"], r["market"], r["side"], r["point"]), []).append(r)
    for key in by:
        rs = sorted(by[key], key=lambda r: r["taken_at"])
        yield key, rs


def _dt_min(a: str, b: str) -> float:
    ta = datetime.fromisoformat(a.replace("Z", "+00:00"))
    tb = datetime.fromisoformat(b.replace("Z", "+00:00"))
    return (tb - ta).total_seconds() / 60


def _is_fixed(ts: str) -> bool:
    """Снимок фикс-агента: taken_at близок к 21:00 МСК (±45 мин).
    Колонки-маркера в снимках нет — детекция по времени запуска."""
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(MSK)
    except (ValueError, AttributeError):
        return False
    return abs(t.hour * 60 + t.minute - FIXED_MSK_HOUR * 60) <= FIXED_TOL_MIN


SOON_MIN = 30                # до старта < 30 мин — бейдж «скоро старт»
GRACE_MIN = 5                # матч начался < 5 мин назад — сигнал ещё свежий
PAST_H = 2                   # насколько назад смотреть начавшиеся матчи (серые строки)
FUTURE_H = 24                # горизонт будущих матчей для лаг-сигналов


def start_info(start: str, now: datetime) -> tuple:
    """(human-строка «матч 18.12 03:00 МСК», минут до старта)."""
    t = datetime.fromisoformat(start.replace("Z", "+00:00"))
    mins = (t - now).total_seconds() / 60
    return "матч " + t.astimezone(MSK).strftime("%d.%m %H:%M") + " МСК", mins


def find(db_path: Optional[str] = None, sports=("hockey", "basketball", "khl"),
         min_ev: float = MIN_EV, min_gap: float = MIN_GAP_MIN,
         max_gap: float = MAX_GAP_MIN,
         now: Optional[datetime] = None) -> List[dict]:
    """Лаг-сигналы: now − 5 мин <= start <= now + 24 ч — прематч и матчи,
    начавшиеся менее 5 минут назад (сигнал ещё свежий). Старше 5 минут от
    старта — не сигнал; для них started() (серые строки «Матч идёт»)."""
    now = now or datetime.now(timezone.utc)
    return _scan(db_path, sports, min_ev, min_gap, max_gap, now,
                 lo=now - timedelta(minutes=GRACE_MIN),
                 hi=now + timedelta(hours=FUTURE_H), strict_lo=False)


def started(db_path: Optional[str] = None, sports=("hockey", "basketball", "khl"),
            min_ev: float = MIN_EV, min_gap: float = MIN_GAP_MIN,
            max_gap: float = MAX_GAP_MIN,
            now: Optional[datetime] = None) -> List[dict]:
    """Начавшиеся 5 мин…2 ч назад матчи со свежей лаг-парой: только
    идентификация (спорт/команды/старт), БЕЗ кэфов/EV/цены — лаг-сигнал
    скрыт, в UI серая некликабельная строка «Матч идёт». Первые 5 минут
    после старта отдаёт find() как свежий сигнал."""
    now = now or datetime.now(timezone.utc)
    rows = _scan(db_path, sports, min_ev, min_gap, max_gap, now,
                 lo=now - timedelta(hours=PAST_H),
                 hi=now - timedelta(minutes=GRACE_MIN), strict_lo=False,
                 strict_hi=True, log_junction=False)
    keys = ("sport", "game_id", "home", "away", "start", "start_human",
            "mins_to_start")
    seen, out = set(), []
    for r in rows:                      # одна строка на матч, не на рынок
        k = (r["sport"], r["game_id"])
        if k in seen:
            continue
        seen.add(k)
        out.append({key: r[key] for key in keys})
    return out


def _scan(db_path, sports, min_ev, min_gap, max_gap, now, lo, hi,
          strict_lo: bool, strict_hi: bool = False,
          log_junction: bool = True) -> List[dict]:
    from . import journal
    db = journal.connect(db_path or journal.DEFAULT_DB)
    out: List[dict] = []
    import sqlite3
    for sport in sports:
        s_t, l_t = TABLES[sport]
        try:
            rows = db.execute(
                f"SELECT l.game_id, l.market, l.side, l.point, l.fair, l.ru, "
                f"s.taken_at, s.start, s.home, s.away FROM {l_t} l "
                f"JOIN {s_t} s ON s.id = l.snapshot_id WHERE l.ru IS NOT NULL "
                f"AND l.fair IS NOT NULL AND l.fair > 0 "
                f"ORDER BY l.game_id, l.market, l.side, l.point, s.taken_at").fetchall()
        except sqlite3.OperationalError:
            continue                    # таблиц вида спорта нет — блок пуст
        if not rows:
            continue
        for (gid, market, side, point), rs in _pairs(rows):
            for old, new in zip(rs, rs[1:]):
                if old["taken_at"] == new["taken_at"]:
                    continue
                # окно матча: прематч (find) или начавшиеся ≤ 2 ч назад
                # (started); сыгранные давно — нет
                try:
                    st = datetime.fromisoformat(new["start"].replace("Z", "+00:00"))
                except (ValueError, AttributeError):
                    continue
                if not ((lo < st if strict_lo else lo <= st)
                        and (st < hi if strict_hi else st <= hi)):
                    continue
                gap = _dt_min(old["taken_at"], new["taken_at"])
                # стык фикс→динамик (один снимок у 21:00 МСК, второй нет):
                # окно до 180 мин; обычные пары динамик-динамик — до max_gap
                junction = _is_fixed(old["taken_at"]) != _is_fixed(new["taken_at"])
                gap_hi = max(max_gap, JUNCTION_MAX_GAP_MIN) if junction else max_gap
                if not (min_gap <= gap <= gap_hi):
                    continue
                odds0, odds1 = 1 / old["fair"], 1 / new["fair"]
                shift = odds1 - odds0
                if abs(shift) < MIN_ODDS_SHIFT:
                    continue
                if abs(new["ru"] - old["ru"]) > PRICE_EPS:
                    continue                     # Пари отреагировала — сигнала нет
                ev = new["fair"] * new["ru"] - 1
                if ev < min_ev:
                    continue
                human, mins = start_info(new["start"], now)
                out.append({"sport": sport, "game_id": gid,
                            "home": new["home"], "away": new["away"],
                            "start": new["start"], "start_human": human,
                            "mins_to_start": round(mins),
                            "market": market, "side": side,
                            "point": point, "fair0": old["fair"], "fair1": new["fair"],
                            "odds0": round(odds0, 3), "odds1": round(odds1, 3),
                            "shift": round(shift, 3), "gap_min": round(gap),
                            "price": new["ru"], "ev": ev, "taken_at": new["taken_at"]})
                if junction and gap > MAX_GAP_MIN and log_junction:
                    _log()
                    logger.info("lag signal с gap %s мин (стык фикс/динамик): "
                                "%s — %s [%s] %s %s %s", round(gap), new["home"],
                                new["away"], sport, market, side, point)
    out.sort(key=lambda s: -s["ev"])
    return out


def start_label(mins: float) -> str:
    """Пометка свежести сигнала: «начался N мин назад» / «скоро старт» /
    «старт через N мин» / «старт через H ч [M мин]»."""
    mins = round(mins)
    if mins < 0:
        return f" ▶ начался {-mins} мин назад"
    if mins < SOON_MIN:
        return f" ⏰ скоро старт (через {mins} мин)"
    if mins >= 60:
        return (f" · старт через {mins // 60} ч"
                + (f" {mins % 60} мин" if mins % 60 else ""))
    return f" · старт через {mins} мин"


def render(signals: List[dict]) -> str:
    if not signals:
        return ("Lag-сигналов нет сегодня — Пари успевает за Pinnacle "
                "(окно 15–120 мин, стык фикс/динамик до 180; "
                "прематч и первые 5 мин после старта, до +24 ч).")
    lines = ["⚡ Lag-сигналы (Pinnacle сдвинулась ≥0.02 кэфа, Пари ещё нет; "
             "прематч и первые 5 мин после старта):"]
    for s in signals[:10]:
        mins = s.get("mins_to_start", 10 ** 9)
        when = start_label(mins)
        lines.append(f"  {s.get('start_human', '')} · {s['home']} — {s['away']} "
                     f"[{s['sport']}]: {s['market']} {s['side']} {s['point']} "
                     f"кэф {s['odds0']:.2f}→{s['odds1']:.2f} ({s['shift']:+.2f}) за {s['gap_min']} мин, "
                     f"Пари {s['price']:.2f} EV {s['ev'] * 100:+.1f}%{when}")
    return "\n".join(lines)


def render_started(rows: List[dict]) -> str:
    """Серые строки «Матч идёт»: начавшиеся матчи со свежей лаг-парой —
    без кэфов/EV/цены, не сигнал и не кликабельно."""
    if not rows:
        return ""
    lines = ["▶ Матч идёт (лаг-сигнал скрыт — детектор только прематч):"]
    for r in rows[:10]:
        lines.append(f"  {r['home']} — {r['away']} [{r['sport']}]: "
                     f"матч идёт ({-r['mins_to_start']} мин после старта)")
    return "\n".join(lines)
