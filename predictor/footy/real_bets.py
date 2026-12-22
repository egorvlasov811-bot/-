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
  note TEXT DEFAULT '',
  closing_pinnacle_odds REAL,   -- закрытие Pinnacle по тому же исходу
  clv REAL,                     -- closing line value: odds / closing − 1
  origin TEXT NOT NULL DEFAULT 'strategy'   -- strategy | shadow (stake=0, аналитика)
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
    cols = {r[1] for r in db.execute("PRAGMA table_info(real_bets)")}
    for c in ("closing_pinnacle_odds", "clv"):
        if c not in cols:   # миграция баз, созданных до CLV-колонок
            db.execute(f"ALTER TABLE real_bets ADD COLUMN {c} REAL")
    db.commit()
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


def _migrate_origin(db: sqlite3.Connection) -> None:
    cols = {r[1] for r in db.execute("PRAGMA table_info(real_bets)")}
    if "origin" not in cols:
        db.execute("ALTER TABLE real_bets ADD COLUMN origin TEXT NOT NULL "
                   "DEFAULT 'strategy'")


def add_bet(db, *, date: str, sport: str, match: str, market: str,
            stake_pct: float, odds: float, side: str = "", point: object = "",
            fair_prob: Optional[float] = None, ev: Optional[float] = None,
            actual_result: str = "open", note: str = "",
            now: Optional[datetime] = None, origin: str = "strategy") -> int:
    """Записывает реальную ставку; EV и P&L рассчитываются автоматически.
    origin='shadow' — аналитическая запись совета со stake=0 (не банк)."""
    db.executescript(SCHEMA)
    _migrate_origin(db)
    day = _check_date(date)
    sp = norm_sport(sport)
    mt = (match or "").strip()
    mk = (market or "").strip().lower()
    sd = (side or "").strip().lower()
    pt = "" if point is None else str(point).strip()
    if not sp or not mt or not mk:
        raise ValueError("sport, match и market обязательны")
    if origin == "shadow":
        stake_pct = 0.0
    elif not (0 < stake_pct <= MAX_STAKE_PCT):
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
        "stake_pct, odds, fair_prob, ev, actual_result, pnl, settled_at, note, origin) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ts, day, sp, mt, mk, sd, pt, round(stake_pct, 6), float(odds),
         fair_prob, ev, res, pnl, settled, (note or "").strip(), origin))
    db.commit()
    return int(cur.lastrowid)


def settle_bet(db, bet_id: int, result: str,
               now: Optional[datetime] = None,
               closing: Optional[float] = None) -> Optional[dict]:
    """Проставляет исход ранее открытой реальной ставки и пересчитывает P&L.
    После закрытия матча дотягивает финальный кэф Pinnacle (closing вручную
    или resolve_closing из журналов/снимков) и считает CLV = odds/closing − 1."""
    db.executescript(SCHEMA)
    _migrate_origin(db)
    row = db.execute("SELECT * FROM real_bets WHERE id=?", (bet_id,)).fetchone()
    if row is None:
        return None
    res = parse_result(result)
    pnl = calc_pnl(row["stake_pct"], row["odds"], res)
    settled = _now_iso(now) if res != "open" else None
    db.execute("UPDATE real_bets SET actual_result=?, pnl=?, settled_at=? WHERE id=?",
               (res, pnl, settled, bet_id))
    if res != "open":
        cl = closing if closing is not None else resolve_closing(db, row)
        if cl and cl > 1.0:
            db.execute("UPDATE real_bets SET closing_pinnacle_odds=?, clv=? WHERE id=?",
                       (cl, row["odds"] / cl - 1.0, bet_id))
    db.commit()
    return dict(db.execute("SELECT * FROM real_bets WHERE id=?", (bet_id,)).fetchone())


def _split_match(match: str):
    import re
    parts = re.split(r"\s+(?:vs\.?|[-–—])\s+", (match or "").strip(), maxsplit=1)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else (None, None)


def resolve_closing(db, row) -> Optional[float]:
    """Финальный кэф Pinnacle по рынку ставки после закрытия матча.
    ml — сырое закрытие из nhl_results/nba_results (журналы дотягивают и
    кэшируют его навсегда); остальные рынки — честный кэф последнего
    предматчевого снимка (1/fair). None — закрытие неизвестно (футбол без
    ручного --closing, нет снимков/результатов).

    Внимание: плановые снимки — фикс 21:00 МСК + динамические каждый час
    за 1–3 ч до матча (ai.footy.line-snapshot-fixed/-dynamic), поэтому
    closing — последний предматчевый снимок: для ночных матчей это обычно
    снимок за 1–3 ч до старта. Более позднего снимка может не быть — это ожидаемо."""
    from . import teams
    home, away = _split_match(row["match"])
    if not home or not away:
        return None
    sport = (row["sport"] or "").upper()
    if sport not in ("NHL", "NBA"):
        return None
    s_t, l_t, r_t = (("nhl_snapshots", "nhl_lines", "nhl_results") if sport == "NHL"
                     else ("nba_snapshots", "nba_lines", "nba_results"))
    try:
        games = db.execute(f"SELECT game_id, home, away, start FROM {s_t} "
                           "GROUP BY game_id").fetchall()
    except sqlite3.OperationalError:
        return None
    g = teams.match_pair(home, away, {(x["home"], x["away"]): x for x in games})
    if g is None:
        return None
    market = (row["market"] or "").lower()
    side = (row["side"] or "").lower()
    if market in ("ml", "moneyline"):
        if side not in ("home", "away"):
            side = "home" if teams.best_match(side, [g["home"]]) else \
                "away" if teams.best_match(side, [g["away"]]) else None
        if side:
            try:
                r = db.execute(f"SELECT ml_home, ml_away FROM {r_t} WHERE game_id=?",
                               (g["game_id"],)).fetchone()
            except sqlite3.OperationalError:
                r = None
            if r and r["ml_home" if side == "home" else "ml_away"]:
                return r["ml_home" if side == "home" else "ml_away"]
    if _is_period_market(market):
        # периодных рынков в nhl_lines нет: закрытие — кэф Пари последней
        # предматчевой строки extra_lines по тому же исходу
        try:
            r = db.execute(
                "SELECT ru FROM extra_lines WHERE home=? AND away=? AND market=? "
                "AND side=? AND point=? AND taken_at <= ? AND ru IS NOT NULL "
                "ORDER BY taken_at DESC LIMIT 1",
                (g["home"], g["away"], market, side, row["point"] or "",
                 g["start"])).fetchone()
        except sqlite3.OperationalError:
            r = None
        if r and r["ru"]:
            return round(r["ru"], 3)
    try:
        r = db.execute(
            f"SELECT l.fair FROM {l_t} l JOIN {s_t} s ON s.id = l.snapshot_id "
            "WHERE s.game_id=? AND l.market=? AND l.side=? AND l.point=? "
            "AND s.taken_at <= s.start AND l.fair IS NOT NULL "
            "ORDER BY s.id DESC LIMIT 1",
            (g["game_id"], market, row["side"] or "", row["point"] or "")).fetchone()
    except sqlite3.OperationalError:
        return None
    return round(1.0 / r["fair"], 3) if r and r["fair"] > 0 else None


def odds_bucket(odds: float) -> str:
    return "<1.5" if odds < 1.5 else "1.5–2.0" if odds < 2.0 \
        else "2.0–3.0" if odds < 3.0 else "≥3.0"


def clv_report(db, days: int = 30, sport: Optional[str] = None,
               now: Optional[datetime] = None) -> dict:
    """CLV-аудит реальных ставок: средний CLV, % положительных, когорты
    спорт × рынок × диапазон кэфов. Только real_bets с известным закрытием."""
    db.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    _migrate_origin(db)
    q = "SELECT * FROM real_bets WHERE actual_result != 'open' AND origin != 'shadow'"
    params: list = []
    if days and days > 0:
        q += " AND date >= ?"
        params.append((now - timedelta(days=days)).date().isoformat())
    if sport:
        q += " AND sport = ?"
        params.append(norm_sport(sport))
    rows = db.execute(q + " ORDER BY date, id", params).fetchall()
    with_clv = [r for r in rows if r["clv"] is not None]

    def agg(rs):
        clvs = [r["clv"] for r in rs]
        return {"n": len(clvs),
                "mean": sum(clvs) / len(clvs) if clvs else None,
                "positive": sum(1 for c in clvs if c > 0) / len(clvs) if clvs else None}

    buckets: Dict[tuple, list] = {}
    for r in with_clv:
        buckets.setdefault((r["sport"], r["market"], odds_bucket(r["odds"])), []).append(r)
    cohorts = [{"sport": k[0], "market": k[1], "odds_range": k[2],
                "label": f"{k[0]} {k[1]} {k[2]}", **agg(rs)}
               for k, rs in sorted(buckets.items())]
    return {"days": days, "sport": norm_sport(sport) if sport else None,
            "settled": len(rows), "with_clv": len(with_clv),
            "coverage": len(with_clv) / len(rows) if rows else None,
            "total": agg(with_clv), "cohorts": cohorts}


def render_clv(rep: dict) -> str:
    period = f"последние {rep['days']} дн." if rep["days"] else "за всё время"
    scope = f" · {rep['sport']}" if rep["sport"] else ""
    lines = [f"📈 CLV РЕАЛЬНЫХ СТАВОК ({period}{scope})",
             "clv = кэф ставки / закрытие Pinnacle − 1; плюс = взяли цену лучше закрытия."]
    t = rep["total"]
    if not t["n"]:
        lines.append(f"Ставок с известным закрытием нет (рассчитано {rep['settled']}). "
                     "Закрытие тянется из журналов НХЛ/НБА при settle или вручную: "
                     "`footy real-bet settle ID --result won --closing 1.85`.")
        return "\n".join(lines)
    lines.append(f"Средний CLV: {_signed_pct2(t['mean'])} · положительных "
                 f"{t['positive'] * 100:.0f}% · n={t['n']} "
                 f"(покрытие {rep['coverage'] * 100:.0f}% рассчитанных)")
    lines.append("Когорты (спорт × рынок × кэф):")
    for c in rep["cohorts"]:
        lines.append(f"  {c['label']}: {_signed_pct2(c['mean'])} · "
                     f"{c['positive'] * 100:.0f}% плюс · n={c['n']}")
    return "\n".join(lines)


def clv_metrics(db, now: Optional[datetime] = None) -> dict:
    """Блок дашборда «CLV-метрики»: средний CLV за 7/30 дней + когорты."""
    return {"d7": clv_report(db, days=7, now=now),
            "d30": clv_report(db, days=30, now=now)}


SIGNIFICANT_N = 30


def brief(db, now: Optional[datetime] = None) -> dict:
    """Сводка real_bets за день/неделю: winrate, P&L, средний CLV + когорты
    спорт × рынок × диапазон кэфа. Когорта «значима» только при n ≥ 30."""
    db.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    out = {}
    _migrate_origin(db)
    for days, key in ((1, "day"), (7, "week")):
        since = (now - timedelta(days=days)).date().isoformat()
        rows = [r for r in db.execute(
            "SELECT * FROM real_bets WHERE actual_result != 'open' AND date >= ? "
            "AND origin != 'shadow' ORDER BY date, id", (since,)).fetchall()]
        decided = [r for r in rows if r["actual_result"] in ("won", "lost")]
        won = sum(1 for r in decided if r["actual_result"] == "won")
        clvs = [r["clv"] for r in rows if r["clv"] is not None]
        buckets: Dict[tuple, list] = {}
        for r in decided:
            buckets.setdefault((r["sport"], r["market"], odds_bucket(r["odds"])),
                               []).append(r)
        cohorts = []
        for k, rs in sorted(buckets.items()):
            w = sum(1 for r in rs if r["actual_result"] == "won")
            cs = [r["clv"] for r in rs if r["clv"] is not None]
            cohorts.append({"label": f"{k[0]} {k[1]} {k[2]}", "n": len(rs),
                            "win_rate": w / len(rs),
                            "clv": sum(cs) / len(cs) if cs else None,
                            "significant": len(rs) >= SIGNIFICANT_N})
        out[key] = {"n": len(decided), "won": won,
                    "win_rate": won / len(decided) if decided else None,
                    "pnl_pct": sum(r["pnl"] or 0.0 for r in rows),
                    "clv": sum(clvs) / len(clvs) if clvs else None,
                    "clv_n": len(clvs), "cohorts": cohorts}
    return out


def render_brief(db, now: Optional[datetime] = None) -> str:
    """Текст /stats: real_bets за день/неделю + когорты (n ≥ 30 — значимо)."""
    b = brief(db, now)
    lines = ["📒 РЕАЛЬНЫЕ СТАВКИ (real_bets)"]
    for key, title in (("day", "За день"), ("week", "За неделю")):
        t = b[key]
        if not t["n"]:
            lines.append(f"{title}: рассчитанных ставок нет.")
            continue
        lines.append(f"{title}: {t['n']} ставок, winrate {t['win_rate'] * 100:.0f}%, "
                     f"P&L {t['pnl_pct'] * 100:+.2f}% банка, "
                     f"CLV {_signed_pct2(t['clv'])} (n={t['clv_n']})")
        for c in t["cohorts"]:
            mark = "значимо" if c["significant"] else "мало данных"
            lines.append(f"  • {c['label']}: {c['n']} ставок, "
                         f"winrate {c['win_rate'] * 100:.0f}%, "
                         f"CLV {_signed_pct2(c['clv'])} — {mark}")
    if not b["day"]["n"] and not b["week"]["n"]:
        lines.append("Добавить: footy real-bet add; расчёт: footy real-bet settle.")
    return "\n".join(lines)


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
    _migrate_origin(db)
    q = "SELECT * FROM real_bets"
    conds, params = ["origin != 'shadow'"], []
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


def render_list(db, status: Optional[str] = None) -> str:
    """Список реальных ставок (новые сверху); status — фильтр исхода."""
    db.executescript(SCHEMA)
    _migrate_origin(db)
    q, params = "SELECT * FROM real_bets WHERE origin != 'shadow'", []
    if status:
        q += " AND actual_result=?"
        params.append(status)
    rows = db.execute(q + " ORDER BY id DESC", params).fetchall()
    if not rows:
        return "Журнал реальных ставок пуст." + (f" (фильтр: {status})" if status else "")
    marks = {"won": "✅", "lost": "❌", "void": "↩️", "open": "⏳"}
    lines = [f"📒 РЕАЛЬНЫЕ СТАВКИ: {len(rows)}" + (f" (фильтр: {status})" if status else "")]
    for r in rows:
        sel = " ".join(x for x in (r["market"], r["side"], r["point"]) if x)
        pnl = f" · P&L {r['pnl'] * 100:+.2f}% банка" if r["pnl"] is not None else " · в игре"
        clv = f" · CLV {r['clv'] * 100:+.2f}%" if r["clv"] is not None else ""
        lines.append(f"{marks.get(r['actual_result'], '•')} №{r['id']} [{r['date']}] "
                     f"{r['match']}: {sel} @{r['odds']:.2f} · "
                     f"{r['stake_pct'] * 100:.2f}% банка · {r['actual_result']}{pnl}{clv}")
    return "\n".join(lines)


def record_shadow(db, v, sport: str, now: Optional[datetime] = None) -> int:
    """Shadow-ставки (19.12): все советы модели, не попавшие в банк/валуи —
    «можно (маржа Пари)», «не брать» (EV ниже маржи Пари, в т.ч. EV<0) или
    0 < EV < BOT_MIN_EV — пишутся в real_bets с origin='shadow', stake_pct=0:
    закрываются evening-settle по счёту и CLV, но не влияют на банк, P&L, STOP
    и экспозицию. Дедуп по (date, match, market, side, point)."""
    from . import preliminary_picks as pp, us_ru
    now = now or datetime.now(timezone.utc)
    g = v.game
    day = g.start[:10]
    match = f"{g.home} vs {g.away}"
    n = 0
    for b in v.bets:
        price = getattr(b, "ru", None)
        if not price or not us_ru.sharp(v, b):
            continue
        ev = b.prob * price - 1
        if not (getattr(b, "play_ok", False) or getattr(b, "lean_ok", False)
                or 0 < ev < pp.BOT_MIN_EV):
            continue
        key = getattr(b, "key", None) or ()
        mk = (key[0] if key else picks.group_of(b.label)).strip().lower()
        sd = (key[1] if len(key) > 1 else "").strip().lower()
        pt = str(key[2]).strip() if len(key) > 2 else ""
        if db.execute("SELECT 1 FROM real_bets WHERE origin='shadow' AND date=? "
                      'AND "match"=? AND market=? AND side=? AND point=?',
                      (day, match, mk, sd, pt)).fetchone():
            continue
        add_bet(db, date=day, sport=sport, match=match, market=mk, side=sd,
                point=pt, stake_pct=0, odds=price, fair_prob=b.prob, ev=ev,
                note="shadow: не для ставки", origin="shadow", now=now)
        n += 1
    return n


PERIOD_MARKETS = ("ptot", "totals_p", "team_totals_p", "spreads_p")


def _is_period_market(market: str) -> bool:
    return market == "ptot" or market.startswith(PERIOD_MARKETS[1:])


def record_shadow_extra(db, v, sport: str, now: Optional[datetime] = None) -> int:
    """Shadow-ноги периодных рынков матча (спека 22.12): последние строки
    extra_lines с ценой Пари и модельной p → real_bets origin='shadow',
    stake 0, дедуп (date, match, market, side, point). Только NHL: у NBA
    нет счёта по половинам/четвертям, ноги висели бы open вечно. Грейд —
    evening-settle (hj.outcome с голами по периодам)."""
    if sport != "nhl":
        return 0
    now = now or datetime.now(timezone.utc)
    g = v.game
    day = g.start[:10]
    match = f"{g.home} vs {g.away}"
    try:
        rows = db.execute(
            "SELECT market, side, point, fair, ru FROM extra_lines "
            "WHERE home=? AND away=? AND ru IS NOT NULL AND fair IS NOT NULL "
            "ORDER BY taken_at DESC", (g.home, g.away)).fetchall()
    except sqlite3.Error:
        return 0
    seen, n = set(), 0
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen or not _is_period_market(r["market"]):
            continue
        seen.add(k)
        if db.execute("SELECT 1 FROM real_bets WHERE origin='shadow' AND date=? "
                      'AND "match"=? AND market=? AND side=? AND point=?',
                      (day, match, *k)).fetchone():
            continue
        add_bet(db, date=day, sport=sport, match=match, market=r["market"],
                side=r["side"], point=r["point"] or "", stake_pct=0,
                odds=r["ru"], fair_prob=r["fair"], ev=r["fair"] * r["ru"] - 1,
                note="shadow: периодный рынок", origin="shadow", now=now)
        n += 1
    return n


def backfill_shadow_extra(db, now: Optional[datetime] = None) -> int:
    """Разовый бэкфилл: все периодные ноги extra_lines (NHL, последняя строка
    на исход) → shadow-строки за день матча, если их ещё нет. Идемпотентно;
    грейд сыгранных — обычным evening-settle."""
    now = now or datetime.now(timezone.utc)
    try:
        rows = db.execute(
            "SELECT home, away, start, market, side, point, fair, ru FROM extra_lines "
            "WHERE sport='hockey' AND ru IS NOT NULL AND fair IS NOT NULL "
            "ORDER BY taken_at DESC").fetchall()
    except sqlite3.Error:
        return 0
    seen, n = set(), 0
    for r in rows:
        k = (r["home"], r["away"], r["market"], r["side"], r["point"])
        if k in seen or not _is_period_market(r["market"]):
            continue
        seen.add(k)
        day = (r["start"] or "")[:10]
        match = f"{r['home']} vs {r['away']}"
        if db.execute("SELECT 1 FROM real_bets WHERE origin='shadow' AND date=? "
                      'AND "match"=? AND market=? AND side=? AND point=?',
                      (day, match, r["market"], r["side"], r["point"])).fetchone():
            continue
        add_bet(db, date=day, sport="nhl", match=match, market=r["market"],
                side=r["side"], point=r["point"] or "", stake_pct=0,
                odds=r["ru"], fair_prob=r["fair"], ev=r["fair"] * r["ru"] - 1,
                note="shadow: периодный рынок (бэкфилл)", origin="shadow", now=now)
        n += 1
    return n


def shadow_report(db, days: int = 7, now: Optional[datetime] = None,
                  date: Optional[str] = None,
                  rows: Optional[list] = None) -> dict:
    """Агрегат shadow-ставок: winrate и средний CLV БЕЗ P&L (stake=0).
    rows — уже отфильтрованные строки (утренний отчёт прячет футбол вне ЛЧ);
    по умолчанию читает все shadow из базы."""
    db.executescript(SCHEMA)
    _migrate_origin(db)
    now = now or datetime.now(timezone.utc)
    if rows is None:
        q = "SELECT * FROM real_bets WHERE origin='shadow'"
        params: list = []
        if date:
            q += " AND date=?"
            params.append(date)
        elif days and days > 0:
            q += " AND date>=?"
            params.append((now - timedelta(days=days)).date().isoformat())
        rows = [dict(r) for r in db.execute(q + " ORDER BY date DESC, id DESC", params)]
    decided = [r for r in rows if r["actual_result"] in ("won", "lost")]
    won = [r for r in decided if r["actual_result"] == "won"]
    lost = [r for r in decided if r["actual_result"] == "lost"]
    clvs = [r["clv"] for r in rows if r["clv"] is not None]
    return {"rows": rows, "n": len(rows), "won": len(won), "lost": len(lost),
            "open": len(rows) - len(decided),
            "winrate": (len(won) / len(decided)) if decided else None,
            "avg_clv": (sum(clvs) / len(clvs)) if clvs else None,
            "clv_n": len(clvs),
            "top_won": sorted(won, key=lambda r: -(r["ev"] or 0))[:3],
            "top_lost": sorted(lost, key=lambda r: -(r["ev"] or 0))[:3]}


def render_shadow(rep: dict) -> str:
    wr = f"{rep['winrate'] * 100:.0f}%" if rep["winrate"] is not None else "—"
    cl = (f"CLV {rep['avg_clv'] * 100:+.1f}%" if rep["avg_clv"] is not None
          else "CLV —")
    lines = [f"👁️ Shadow (аналитика): {rep['n']} ставок, {rep['won']} зашло "
             f"({wr}), {cl} (n={rep['clv_n']}). Без P&L: stake=0."]
    for r in rep["top_won"]:
        sel = " ".join(x for x in (r["market"], r["side"], r["point"]) if x)
        lines.append(f"  Топ: {r['match']} {sel} EV{(r['ev'] or 0) * 100:+.0f}% ✅")
    for r in rep["top_lost"]:
        sel = " ".join(x for x in (r["market"], r["side"], r["point"]) if x)
        lines.append(f"  Промах: {r['match']} {sel} EV{(r['ev'] or 0) * 100:+.0f}% ❌")
    return "\n".join(lines)
