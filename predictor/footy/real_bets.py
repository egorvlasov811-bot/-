"""Журнал реальных ставок (реально поставленных денег) и когортный аудит.

В отличие от бумажных контуров (picks/coupons, nhl_journal, nba_journal),
таблица real_bets фиксирует только те ставки, которые действительно были
сделаны в букмекерской конторе. Когортная статистика (`stats`) считается
ИСКЛЮЧИТЕЛЬНО по real_bets: таблицы nhl_results / nba_results и виртуальные
купоны здесь не используются.

Единицы хранения (как в value_bets / express / advice_journal — доли):
  stake_pct — доля банка (0.005 = 0.5% банка);
  fair_prob — вероятность модели (0.54 = 54%);
  ev        — математическое ожидание fair_prob * odds - 1 (0.044 = +4.4%);
  pnl       — прибыль/убыток в доле банка (+0.0066 = +0.66%, -0.005 = -0.5%).

CLI:
  python -m footy real-bet add                 # интерактивный ввод всех полей
  python -m footy real-bet add --sport nhl ... # неинтерактивный режим (флаги)
  python -m footy real-bet settle 12 --result won
  python -m footy real-bet stats [--days 90] [--sport nhl] [--merge-points]
"""

from __future__ import annotations

import sqlite3
from datetime import date as date_cls, datetime, timedelta, timezone
from typing import Dict, List, Optional, TextIO

from . import picks

SCHEMA = """
CREATE TABLE IF NOT EXISTS real_bets (
  id INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  date TEXT NOT NULL,
  sport TEXT NOT NULL,
  "match" TEXT NOT NULL,
  market TEXT NOT NULL,
  side TEXT DEFAULT '',
  point TEXT DEFAULT '',
  stake_pct REAL NOT NULL,
  odds REAL NOT NULL,
  fair_prob REAL,
  ev REAL,
  actual_result TEXT NOT NULL DEFAULT 'open',
  pnl REAL,
  settled_at TEXT,
  note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS real_bets_date ON real_bets(date DESC);
CREATE INDEX IF NOT EXISTS real_bets_cohort ON real_bets(sport, market, side, point);
"""

RESULTS = ("open", "won", "lost", "void")
MAX_STAKE_PCT = 0.05          # аварийный потолок 5% банка на одну ставку
WARN_STAKE_PCT = 0.007        # рабочий потолок одинара 0.7% банка

RESULT_ALIASES = {
    "": "open", "open": "open", "pending": "open", "ждет": "open", "ожидается": "open",
    "won": "won", "win": "won", "w": "won", "1": "won", "зашло": "won",
    "выигрыш": "won", "победа": "won",
    "lost": "lost", "loss": "lost", "lose": "lost", "l": "lost", "0": "lost",
    "не зашло": "lost", "проигрыш": "lost", "луз": "lost",
    "void": "void", "push": "void", "v": "void", "0.5": "void", "возврат": "void",
    "отмена": "void",
}


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    db = picks.connect(path)
    db.executescript(SCHEMA)
    return db


def _now_iso(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def norm_sport(sport: str) -> str:
    s = (sport or "").strip().lower()
    if s in ("nhl", "нхл", "hockey"):
        return "NHL"
    if s in ("nba", "нба", "basketball"):
        return "NBA"
    if s in ("football", "soccer", "футбол"):
        return "football"
    return s.upper() if s else ""


def parse_result(value: str) -> str:
    r = RESULT_ALIASES.get((value or "").strip().lower())
    if r is None:
        raise ValueError(f"неизвестный исход {value!r}: ожидается won/lost/void/open "
                         f"(или 1/0/0.5/пусто)")
    return r


def parse_stake_pct(value: str) -> float:
    """Принимает '0.5%' / '0.5' (в % банка) или долю '0.005'. Возвращает долю."""
    raw = (value or "").strip().replace(",", ".")
    if not raw:
        raise ValueError("размер ставки обязателен")
    if raw.endswith("%"):
        pct = float(raw[:-1]) / 100.0
    else:
        x = float(raw)
        # рабочие ставки системы <= 0.7% банка: значение > 0.2 однозначно в процентах
        pct = x / 100.0 if x > 0.2 else x
    if not (0 < pct <= MAX_STAKE_PCT):
        raise ValueError(f"ставка {pct * 100:g}% банка вне допустимого диапазона "
                         f"(0; {MAX_STAKE_PCT * 100:g}%]")
    return pct


def parse_prob(value: str) -> Optional[float]:
    raw = (value or "").strip().replace(",", ".")
    if not raw:
        return None
    if raw.endswith("%"):
        x = float(raw[:-1]) / 100.0
    else:
        x = float(raw)
        if x > 1.0:
            x /= 100.0
    if not (0 < x < 1.0):
        raise ValueError(f"вероятность {value!r} должна быть в (0, 1) или в процентах (0, 100)")
    return x


def calc_ev(fair_prob: Optional[float], odds: float) -> Optional[float]:
    return round(fair_prob * odds - 1.0, 6) if fair_prob is not None else None


def calc_pnl(stake_pct: float, odds: float, result: str) -> Optional[float]:
    if result == "won":
        return round(stake_pct * (odds - 1.0), 6)
    if result == "lost":
        return round(-stake_pct, 6)
    if result == "void":
        return 0.0
    return None


def _check_date(value: str) -> str:
    try:
        return date_cls.fromisoformat((value or "").strip()[:10]).isoformat()
    except ValueError:
        raise ValueError(f"некорректная дата {value!r}: нужен формат ГГГГ-ММ-ДД")


def add_bet(db, *, date: str, sport: str, match: str, market: str,
            stake_pct: float, odds: float, side: str = "", point: object = "",
            fair_prob: Optional[float] = None, ev: Optional[float] = None,
            actual_result: str = "open", note: str = "",
            now: Optional[datetime] = None) -> int:
    """Записывает реальную ставку; EV и P&L рассчитываются автоматически."""
    db.executescript(SCHEMA)
    day = _check_date(date)
    sp = norm_sport(sport)
    mt = (match or "").strip()
    mk = (market or "").strip().lower()
    sd = (side or "").strip().lower()
    pt = "" if point is None else str(point).strip()
    if not sp or not mt or not mk:
        raise ValueError("sport, match и market обязательны")
    if not (0 < stake_pct <= MAX_STAKE_PCT):
        raise ValueError(f"stake_pct {stake_pct} вне диапазона (0; {MAX_STAKE_PCT}]")
    if odds <= 1.0:
        raise ValueError(f"кэф {odds} должен быть > 1.0")
    if fair_prob is not None and not (0 < fair_prob < 1.0):
        raise ValueError(f"fair_prob {fair_prob} должен быть в (0, 1)")
    res = parse_result(actual_result)
    if ev is None:
        ev = calc_ev(fair_prob, odds)
    pnl = calc_pnl(stake_pct, odds, res)
    ts = _now_iso(now)
    settled = ts if res != "open" else None
    cur = db.execute(
        'INSERT INTO real_bets (created_at, date, sport, "match", market, side, point, '
        "stake_pct, odds, fair_prob, ev, actual_result, pnl, settled_at, note) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ts, day, sp, mt, mk, sd, pt, round(stake_pct, 6), float(odds),
         fair_prob, ev, res, pnl, settled, (note or "").strip()))
    db.commit()
    return int(cur.lastrowid)


def settle_bet(db, bet_id: int, result: str,
               now: Optional[datetime] = None) -> Optional[dict]:
    """Проставляет исход ранее открытой реальной ставки и пересчитывает P&L."""
    db.executescript(SCHEMA)
    row = db.execute("SELECT * FROM real_bets WHERE id=?", (bet_id,)).fetchone()
    if row is None:
        return None
    res = parse_result(result)
    pnl = calc_pnl(row["stake_pct"], row["odds"], res)
    settled = _now_iso(now) if res != "open" else None
    db.execute("UPDATE real_bets SET actual_result=?, pnl=?, settled_at=? WHERE id=?",
               (res, pnl, settled, bet_id))
    db.commit()
    return dict(db.execute("SELECT * FROM real_bets WHERE id=?", (bet_id,)).fetchone())


def _cohort(row, merge_points: bool) -> tuple:
    sp, mk = row["sport"], row["market"]
    sd = row["side"] or ""
    pt = "" if merge_points else (row["point"] or "")
    if mk in ("totals", "regtot", "spreads", "regsp", "team"):
        return (sp, mk, sd, pt)
    if mk in ("ml", "moneyline", "outcome", "1x2"):
        # фавориты (<2.00) и андердоги (>=2.00) — разные стратегии и разная дисперсия
        tier = "андердоги" if row["odds"] >= 2.0 else "фавориты"
        return (sp, "ml", tier, "")
    return (sp, mk, sd, "")


def _cohort_label(key: tuple) -> str:
    sp, mk, sd, pt = key
    if mk == "ml" and sd in ("андердоги", "фавориты"):
        mark = "≥2.0" if sd == "андердоги" else "<2.0"
        return f"{sp} ML {sd} (кэф {mark})"
    if mk == "totals":
        side_ru = {"over": "Over", "under": "Under"}.get(sd, sd.capitalize())
        return f"{sp} Totals {side_ru}{' ' + pt if pt else ''}".strip()
    if mk == "spreads":
        return f"{sp} Spread {sd}{' ' + pt if pt else ''}".strip()
    parts = [sp, mk.capitalize(), sd, pt]
    return " ".join(p for p in parts if p)


def stats(db, days: int = 90, sport: Optional[str] = None,
          merge_points: bool = False, now: Optional[datetime] = None) -> dict:
    """Когортный аудит реальных ставок. Читает ТОЛЬКО таблицу real_bets —
    никаких обращений к nhl_results / nba_results или виртуальным купонам."""
    db.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    q = "SELECT * FROM real_bets"
    conds, params = [], []
    if days and days > 0:
        since = (now - timedelta(days=days)).date().isoformat()
        conds.append("date >= ?")
        params.append(since)
    if sport:
        conds.append("sport = ?")
        params.append(norm_sport(sport))
    if conds:
        q += " WHERE " + " AND ".join(conds)
    rows = db.execute(q + " ORDER BY date, id", params).fetchall()

    buckets: Dict[tuple, dict] = {}
    for r in rows:
        key = _cohort(r, merge_points)
        b = buckets.setdefault(key, {
            "key": "|".join(key), "label": _cohort_label(key),
            "sport": key[0], "market": key[1], "side": key[2], "point": key[3],
            "n": 0, "won": 0, "void": 0, "open": 0,
            "odds_sum": 0.0, "prob_sum": 0.0, "prob_n": 0, "ev_sum": 0.0, "ev_n": 0,
            "staked_pct": 0.0, "pnl_pct": 0.0, "last_date": r["date"],
        })
        b["last_date"] = max(b["last_date"], r["date"])
        res = r["actual_result"]
        if res == "open":
            b["open"] += 1
            continue
        b["odds_sum"] += r["odds"]
        if r["fair_prob"] is not None:
            b["prob_sum"] += r["fair_prob"]
            b["prob_n"] += 1
        if r["ev"] is not None:
            b["ev_sum"] += r["ev"]
            b["ev_n"] += 1
        if res == "void":
            b["void"] += 1
            continue
        b["n"] += 1
        b["won"] += 1 if res == "won" else 0
        b["staked_pct"] += r["stake_pct"]
        b["pnl_pct"] += r["pnl"] or 0.0

    cohorts = sorted(buckets.values(), key=lambda c: (c["pnl_pct"] / c["staked_pct"]
                    if c["staked_pct"] else -1e9), reverse=True)
    for c in cohorts:
        _finalize(c)
    decided = [c for c in cohorts if c["n"] > 0]
    total = {
        "n": sum(c["n"] for c in decided),
        "won": sum(c["won"] for c in decided),
        "void": sum(c["void"] for c in cohorts),
        "open": sum(c["open"] for c in cohorts),
        "staked_pct": sum(c["staked_pct"] for c in decided),
        "pnl_pct": sum(c["pnl_pct"] for c in decided),
        "last_date": max((c["last_date"] for c in cohorts), default=None),
        "odds_sum": sum(c["odds_sum"] for c in decided),
        "prob_sum": sum(c["prob_sum"] for c in cohorts),
        "prob_n": sum(c["prob_n"] for c in cohorts),
        "ev_sum": sum(c["ev_sum"] for c in cohorts),
        "ev_n": sum(c["ev_n"] for c in cohorts),
    }
    _finalize(total)
    return {"days": days, "sport": norm_sport(sport) if sport else None,
            "cohorts": cohorts, "total": total,
            "bets_total": len(rows)}


def _finalize(c: dict) -> None:
    c["win_rate"] = c["won"] / c["n"] if c["n"] else None
    c["roi"] = c["pnl_pct"] / c["staked_pct"] if c["staked_pct"] > 0 else None
    c["avg_odds"] = c["odds_sum"] / c["n"] if c["n"] else None
    c["avg_prob"] = c["prob_sum"] / c["prob_n"] if c["prob_n"] else None
    c["avg_ev"] = c["ev_sum"] / c["ev_n"] if c["ev_n"] else None
    c["pnl_pct"] = round(c["pnl_pct"], 6)
    c["staked_pct"] = round(c["staked_pct"], 6)


def _signed_pct(x: Optional[float]) -> str:
    return "—" if x is None else f"{x * 100:+.1f}%"


def _signed_pct2(x: Optional[float]) -> str:
    return "—" if x is None else f"{x * 100:+.2f}%"


def render_stats(rep: dict) -> str:
    period = f"последние {rep['days']} дн." if rep["days"] else "за всё время"
    scope = f" · {rep['sport']}" if rep["sport"] else ""
    lines = [
        f"📊 ЖУРНАЛ РЕАЛЬНЫХ СТАВОК ({period}{scope})",
        "Источник: ТОЛЬКО real_bets (фактические ставки; nhl_results/nba_results "
        "и виртуальные купоны не учитываются).",
    ]
    if not rep["bets_total"]:
        lines.append("Реальных ставок за период пока нет — добавьте через "
                     "`footy real-bet add`.")
        return "\n".join(lines)

    for c in rep["cohorts"]:
        if not c["n"]:
            lines.append(f"• {c['label']}: рассчитанных нет "
                         f"(в игре {c['open']}, возвратов {c['void']})")
            continue
        tail = []
        if c["avg_prob"] is not None:
            tail.append(f"модель ждала {c['avg_prob'] * 100:.1f}%")
        if c["avg_odds"] is not None:
            tail.append(f"ср. кэф {c['avg_odds']:.2f}")
        if c["avg_ev"] is not None:
            tail.append(f"ср. EV {_signed_pct(c['avg_ev'])}")
        extra = f" · возвратов {c['void']}" if c["void"] else ""
        extra += f" · в игре {c['open']}" if c["open"] else ""
        lines.append(
            f"{c['label']}: {c['n']} ставок, Win Rate {c['win_rate'] * 100:.1f}%, "
            f"ROI {_signed_pct(c['roi'])} · P&L {_signed_pct2(c['pnl_pct'])} банка · "
            f"риск {c['staked_pct'] * 100:.2f}% банка ({'; '.join(tail)}){extra}")

    t = rep["total"]
    lines += ["", f"ИТОГО: {t['n']} ставок, Win Rate "
              f"{t['win_rate'] * 100:.1f}%, ROI {_signed_pct(t['roi'])} · "
              f"P&L {_signed_pct2(t['pnl_pct'])} банка · оборот "
              f"{t['staked_pct'] * 100:.2f}% банка"
              + (f" · возвратов {t['void']}" if t["void"] else "")
              + (f" · открыто {t['open']}" if t["open"] else "")]
    return "\n".join(lines)


def interactive_add(db, args, input_fn=None, out: TextIO = None) -> int:
    """Интерактивный опрос всех параметров ставки с автоматическим расчётом EV/P&L."""
    import sys
    input_fn = input_fn or input
    out = out or sys.stdout
    def ask(prompt: str, default: Optional[str] = None, required: bool = True,
            cast=None):
        while True:
            suffix = f" [{default}]" if default is not None else ""
            raw = input_fn(f"{prompt}{suffix}: ").strip()
            if not raw and default is not None:
                raw = str(default)
            if not raw and not required:
                return None
            try:
                val = cast(raw) if cast else raw
                if required and (val is None or val == ""):
                    raise ValueError("поле обязательно")
                return val
            except ValueError as e:
                print(f"  ! {e}", file=out)

    print("Новая реальная ставка (все суммы — в % банка, P&L посчитается автоматически):",
          file=out)
    day = ask("Дата матча (ГГГГ-ММ-ДД)", date_cls.today().isoformat(),
              cast=lambda s: _check_date(s))
    sport = ask("Вид спорта (nhl / nba / football)", "nhl", cast=norm_sport)
    match = ask("Матч (например Nashville vs Chicago)")
    market = ask("Рынок (totals / ml / spreads / team)", "totals",
                 cast=lambda s: s.strip().lower())
    side = ask("Сторона (over / under / home / away)", "", required=False,
               cast=lambda s: s.strip().lower()) or ""
    point = ask("Линия/очки (например 6.5; пусто для ML)", "", required=False) or ""
    stake_pct = ask("Размер ставки, % банка (например 0.5)", cast=parse_stake_pct)
    odds = ask("Коэффициент букмекера (например 1.95)",
               cast=lambda s: float(s.replace(",", ".")))
    fair_prob = ask("Вероятность модели, % (например 54; пусто — пропустить)", "",
                    required=False, cast=parse_prob)
    ev = calc_ev(fair_prob, odds)
    if ev is not None:
        print(f"  → Рассчитанный EV: {ev * 100:+.2f}%", file=out)
    result = ask("Реальный исход (won / lost / void / open или 1 / 0 / 0.5)", "open",
                 cast=parse_result)
    bet_id = add_bet(db, date=day, sport=sport, match=match, market=market, side=side,
                     point=point, stake_pct=stake_pct, odds=odds, fair_prob=fair_prob,
                     ev=ev, actual_result=result, now=getattr(args, "now", None))
    row = db.execute("SELECT * FROM real_bets WHERE id=?", (bet_id,)).fetchone()
    print(render_bet(row), file=out)
    return 0


def render_bet(row) -> str:
    pnl = "в игре" if row["pnl"] is None else f"{row['pnl'] * 100:+.2f}% банка"
    ev = "—" if row["ev"] is None else f"{row['ev'] * 100:+.2f}%"
    pr = "—" if row["fair_prob"] is None else f"{row['fair_prob'] * 100:.1f}%"
    sel = " ".join(x for x in (row["market"], row["side"], row["point"]) if x)
    return (f"✅ Записана реальная ставка №{row['id']}: [{row['sport']}] {row['match']} — "
            f"{sel} @{row['odds']:.2f} · риск {row['stake_pct'] * 100:.2f}% банка · "
            f"prob {pr} · EV {ev} · исход {row['actual_result']} · P&L {pnl}")
