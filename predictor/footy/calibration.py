"""Адаптивная калибровка модельных вероятностей по реальным ставкам (CLV).

Слой поверх модели: корректирует ТОЛЬКО мнение модели (как hockey_factors),
честную линию Pinnacle и цены контор не трогает. Метод — Platt scaling
p' = sigmoid(a·logit(p) + b), fit по фактическим исходам real_bets
(fair_prob → won/lost), триггер — отрицательный CLV когорты.

Защиты от переобучения на малой выборке (аудит 16.12: n=123, non-monotonic):
  * минимум MIN_N=50 рассчитанных ставок на вид спорта (последние 100);
  * калибровка только если есть когорта (спорт×рынок×кэф) с n≥30 и CLV<0;
  * монотонность a>0, a∈[0.5,1.5], b∈[−0.3,0.3];
  * максимальный сдвиг вероятности ≤ MAX_SHIFT_PP=5 п.п. (иначе отказ);
  * выключатель FOOTY_ADAPTIVE_CALIBRATION=0.

Коэффициенты — в calibration_params. Авто-СТАВОК нет: только поправка
вероятностей и рекомендации (auto_audit).
"""
from __future__ import annotations

import math
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MIN_N = 50                 # минимум рассчитанных ставок на вид спорта
COHORT_MIN_N = 30          # значимая когорта для триггера по CLV
MAX_SHIFT_PP = 5.0         # потолок сдвига вероятности, п.п.
A_RANGE = (0.5, 1.5)
B_RANGE = (-0.3, 0.3)
SPORTS = ("NHL", "NBA", "KHL")
# адаптивный blend (18.12): вес модели в смеси с Shin-рынком, учится по rolling CLV
BLEND_DEFAULT = 0.5        # дефолт при пустой таблице
# коридор обновлений [0.3, 1.0]: модель не исчезает, но может вернуть вес
# при подтверждённом CLV; верх 1.0 = сид NHL/NBA не схлопывается первым шагом
BLEND_MIN = float(os.environ.get("FOOTY_BLEND_MIN", "0.3"))
BLEND_MAX = float(os.environ.get("FOOTY_BLEND_MAX", "1.0"))
BLEND_RANGE = (BLEND_MIN, BLEND_MAX)
BLEND_LR = float(os.environ.get("FOOTY_BLEND_LR", "0.1"))
BLEND_MIN_N = 10           # меньше ставок — шум, не обновляем
BLEND_WINDOW = 30          # rolling-окно CLV (последние ставки)
# сид текущими эффективными весами модели: NHL/NBA blend сегодня нет (1.0),
# football — MARKET_WEIGHT 0.9 рынка = 0.1 модели; поведение не меняется
# до первого CLV-обновления с n≥10 (вес ползёт от сида внутри [0.3, 1.0])
SEED_BLEND = {"NHL": 1.0, "NBA": 1.0, "KHL": 1.0, "FOOTBALL": 0.1}
_SPORT_ALIAS = {"HOCKEY": "NHL", "BASKETBALL": "NBA", "SOCCER": "FOOTBALL"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS calibration_params (
  sport TEXT PRIMARY KEY, a REAL NOT NULL, b REAL NOT NULL,
  n INTEGER NOT NULL, clv_mean REAL, max_shift_pp REAL, updated_at TEXT,
  blend REAL, blend_n INTEGER, blend_clv_mean REAL
);
"""


def enabled() -> bool:
    return os.environ.get("FOOTY_ADAPTIVE_CALIBRATION", "1") != "0"


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    from . import journal
    db = journal.connect(path or journal.DEFAULT_DB)
    db.executescript(SCHEMA)
    _migrate_blend(db)
    return db


def _ensure_blend_cols(db: sqlite3.Connection) -> None:
    cols = {r[1] for r in db.execute("PRAGMA table_info(calibration_params)")}
    for c, decl in (("blend", "REAL"), ("blend_n", "INTEGER"),
                    ("blend_clv_mean", "REAL")):
        if c not in cols:
            db.execute(f"ALTER TABLE calibration_params ADD COLUMN {c} {decl}")


def _migrate_blend(db: sqlite3.Connection) -> None:
    _ensure_blend_cols(db)
    # сид только отсутствующих строк: в steady-state ни одной записи —
    # иначе connect() внутри analyze берёт WAL write-lock и сам себя
    # блокирует, если вызывающий держит незакоммиченную транзакцию
    have = {r[0] for r in db.execute("SELECT sport FROM calibration_params")}
    missing = [(sp, w) for sp, w in SEED_BLEND.items() if sp not in have]
    if missing:
        db.executemany("INSERT OR IGNORE INTO calibration_params (sport, a, b, n, blend) "
                       "VALUES (?,?,?,0,?)", [(sp, 1.0, 0.0, w) for sp, w in missing])
        db.commit()


def _sport_key(sport: str) -> str:
    s = (sport or "").upper()
    return _SPORT_ALIAS.get(s, s)


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def platt(p: float, a: float, b: float) -> float:
    return _sigmoid(a * _logit(p) + b)


def fit_platt(pairs: List[tuple]) -> tuple:
    """Platt scaling: градиентный спуск по log-loss (чистый python, без numpy).
    pairs: [(prob, won01)]. Старт a=1, b=0 (тождество)."""
    xs = [(_logit(p), float(y)) for p, y in pairs]
    a, b = 1.0, 0.0
    lr = 0.5
    for _ in range(2000):
        ga = gb = 0.0
        for x, y in xs:
            r = _sigmoid(a * x + b) - y
            ga += r * x
            gb += r
        ga /= len(xs)
        gb /= len(xs)
        a -= lr * ga
        b -= lr * gb
        if abs(ga) < 1e-7 and abs(gb) < 1e-7:
            break
    return a, b


def _settled_rows(db, sport: Optional[str], days: int, limit: int,
                  now: datetime) -> list:
    q = ("SELECT * FROM real_bets WHERE actual_result IN ('won','lost') "
         "AND fair_prob IS NOT NULL")
    params: list = []
    if sport:
        q += " AND sport=?"
        params.append(sport.upper())
    if days and days > 0:
        q += " AND date >= ?"
        params.append((now - timedelta(days=days)).date().isoformat())
    q += " ORDER BY date DESC, id DESC LIMIT ?"
    params.append(limit)
    try:
        return db.execute(q, params).fetchall()
    except sqlite3.OperationalError:
        return []


def cohort_key(r) -> tuple:
    from .real_bets import odds_bucket
    return (r["sport"], r["market"], odds_bucket(r["odds"]))


def fit(db, sport: str, days: int = 0, limit: int = 100,
        now: Optional[datetime] = None) -> dict:
    """Калибровка вида спорта по последним limit рассчитанным ставкам.
    Возвращает {"fitted": bool, ...} — причины отказа в reason."""
    from .real_bets import odds_bucket
    now = now or datetime.now(timezone.utc)
    sport = sport.upper()
    rows = _settled_rows(db, sport, days, limit, now)
    if len(rows) < MIN_N:
        return {"sport": sport, "fitted": False,
                "reason": f"недостаточно данных: {len(rows)} < {MIN_N}"}
    buckets: dict = {}
    for r in rows:
        if r["clv"] is not None:
            buckets.setdefault(cohort_key(r), []).append(r["clv"])
    trigger = [(k, sum(v) / len(v)) for k, v in buckets.items()
               if len(v) >= COHORT_MIN_N and sum(v) / len(v) < 0]
    if not trigger:
        return {"sport": sport, "fitted": False,
                "reason": f"нет когорты n≥{COHORT_MIN_N} с отрицательным CLV"}
    a, b = fit_platt([(r["fair_prob"], 1 if r["actual_result"] == "won" else 0)
                      for r in rows])
    if a <= 0:
        return {"sport": sport, "fitted": False,
                "reason": f"немонотонный fit (a={a:.2f}≤0) — отклонён"}
    a = min(max(a, A_RANGE[0]), A_RANGE[1])
    b = min(max(b, B_RANGE[0]), B_RANGE[1])
    grid = [i / 100 for i in range(5, 100, 5)]
    shift = max(abs(platt(p, a, b) - p) for p in grid) * 100
    if shift > MAX_SHIFT_PP:
        return {"sport": sport, "fitted": False,
                "reason": f"сдвиг {shift:.1f} п.п. > потолка {MAX_SHIFT_PP:g} — отклонён"}
    clvs = [r["clv"] for r in rows if r["clv"] is not None]
    clv_mean = sum(clvs) / len(clvs) if clvs else None
    # upsert, не REPLACE: колонки blend/blend_n/blend_clv_mean должны пережить fit
    db.execute("INSERT INTO calibration_params "
               "(sport, a, b, n, clv_mean, max_shift_pp, updated_at) VALUES (?,?,?,?,?,?,?) "
               "ON CONFLICT(sport) DO UPDATE SET a=excluded.a, b=excluded.b, n=excluded.n, "
               "clv_mean=excluded.clv_mean, max_shift_pp=excluded.max_shift_pp, "
               "updated_at=excluded.updated_at",
               (sport, a, b, len(rows), clv_mean, shift,
                now.isoformat(timespec="seconds")))
    db.commit()
    return {"sport": sport, "fitted": True, "a": a, "b": b, "n": len(rows),
            "clv_mean": clv_mean, "max_shift_pp": shift,
            "trigger": [{"cohort": " ".join(k), "clv": v} for k, v in trigger]}


def recalibrate(db, sport: Optional[str] = None, days: int = 0,
                now: Optional[datetime] = None) -> List[dict]:
    db.executescript(SCHEMA)
    sports = (sport.upper(),) if sport else SPORTS
    return [fit(db, s, days=days, now=now) for s in sports]


def render_recalibration(reps: List[dict]) -> str:
    lines = ["🎯 КАЛИБРОВКА МОДЕЛИ (Platt по real_bets, только модельные вероятности)"]
    for r in reps:
        if not r["fitted"]:
            lines.append(f"{r['sport']}: без изменений — {r['reason']}")
            continue
        lines.append(f"{r['sport']}: a={r['a']:.3f}, b={r['b']:+.3f} · n={r['n']} · "
                     f"CLV {r['clv_mean'] * 100:+.2f}% · макс. сдвиг "
                     f"{r['max_shift_pp']:.1f} п.п.")
        for p in (0.5, 0.7, 0.9):
            lines.append(f"  было {p * 100:.0f}%, стало {platt(p, r['a'], r['b']) * 100:.0f}% "
                         "после калибровки")
    lines.append("Авто-ставок нет: калибровка меняет только вероятности модели.")
    return "\n".join(lines)


def get_params(db, sport: str) -> Optional[tuple]:
    try:
        r = db.execute("SELECT a, b FROM calibration_params WHERE sport=?",
                       (sport.upper(),)).fetchone()
    except sqlite3.OperationalError:
        return None
    return (r["a"], r["b"]) if r else None


def adjust(db, sport: str, p: Optional[float]) -> Optional[float]:
    """Применить сохранённые коэффициенты к модельной вероятности."""
    if p is None or not enabled():
        return p
    pr = get_params(db, sport)
    if pr is None:
        return p
    return platt(p, pr[0], pr[1])


def apply_hockey(v) -> None:
    """Поправка модельных вероятностей NHL (мнение модели, не линия Pinnacle)."""
    if not enabled():
        return
    try:
        db = connect()
        m = v.model
        if "ml_home" in m and "ml_away" in m:
            mh = adjust(db, "NHL", m["ml_home"])
            m["ml_home"], m["ml_away"] = mh, 1 - mh
        for k in list(m):
            if k.startswith(("over_", "pl_")):
                m[k] = adjust(db, "NHL", m[k])
        if all(k in m for k in ("reg_home", "reg_tie", "reg_away")):
            rh, ra = adjust(db, "NHL", m["reg_home"]), adjust(db, "NHL", m["reg_away"])
            tie = max(0.0, 1 - rh - ra)
            s = rh + ra + tie
            m["reg_home"], m["reg_away"], m["reg_tie"] = rh / s, ra / s, tie / s
    except Exception as e:
        print(f"calibration hockey: {e}")


def apply_basketball(m: dict) -> None:
    """Поправка p_home NBA; margin пересчитывается, чтобы p_cover/p_over
    (функции от margin/total) сдвинулись согласованно."""
    if not enabled():
        return
    try:
        from statistics import NormalDist
        db = connect()
        p = adjust(db, "NBA", m.get("p_home"))
        if p is None or p == m.get("p_home"):
            return
        m["p_home"] = p
        m["margin"] = m["sigma"] * NormalDist().inv_cdf(min(max(p, 1e-6), 1 - 1e-6))
    except Exception as e:
        print(f"calibration basketball: {e}")


def maybe_recalibrate(db, now: Optional[datetime] = None) -> List[dict]:
    """После settle: перекалибровка, если накопилось ≥50 новых рассчитанных
    ставок с момента последней калибровки (или она ещё не делалась)."""
    if not enabled():
        return []
    db.executescript(SCHEMA)
    out = []
    for sp in SPORTS:
        try:
            n = db.execute("SELECT COUNT(*) FROM real_bets WHERE sport=? AND "
                           "actual_result IN ('won','lost') AND fair_prob IS NOT NULL",
                           (sp,)).fetchone()[0]
            row = db.execute("SELECT n FROM calibration_params WHERE sport=?",
                             (sp,)).fetchone()
        except sqlite3.OperationalError:
            continue
        base = row["n"] if row else 0
        if n - base >= MIN_N:
            out.append(fit(db, sp, now=now))
    return out


# ------------------------------------------------------------------ адаптивный blend
def get_blend(sport: str, db=None) -> float:
    """Вес модели в смеси с Shin-рынком; пустая таблица/запись → BLEND_DEFAULT.
    Сид миграции хранит текущие эффективные веса (NHL/NBA 1.0, football 0.1)."""
    db = db or connect()
    try:
        r = db.execute("SELECT blend FROM calibration_params WHERE sport=?",
                       (_sport_key(sport),)).fetchone()
    except sqlite3.OperationalError:
        return BLEND_DEFAULT
    return float(r["blend"]) if r and r["blend"] is not None else BLEND_DEFAULT


def update_calibration(sport: str, clv_values: List[float], db=None,
                       now: Optional[datetime] = None) -> dict:
    """blend_new = clamp(blend_old + BLEND_LR·clv_mean): отрицательный CLV
    снижает вес модели (больше доверия рынку), положительный — повышает.
    n < BLEND_MIN_N → без обновления (шум малой выборки)."""
    now = now or datetime.now(timezone.utc)
    key = _sport_key(sport)
    vals = [float(v) for v in clv_values if v is not None]
    n = len(vals)
    if n < BLEND_MIN_N:
        return {"sport": key, "updated": False, "n": n,
                "reason": f"мало данных: n={n} < {BLEND_MIN_N}"}
    mean = sum(vals) / n
    db = db or connect()
    db.executescript(SCHEMA)      # соединение могло прийти без таблицы (settle)
    _ensure_blend_cols(db)
    old = get_blend(key, db)
    new = min(max(old + BLEND_LR * mean, BLEND_RANGE[0]), BLEND_RANGE[1])
    db.execute("INSERT INTO calibration_params "
               "(sport, a, b, n, blend, blend_n, blend_clv_mean, updated_at) "
               "VALUES (?,?,?,0,?,?,?,?) ON CONFLICT(sport) DO UPDATE SET "
               "blend=excluded.blend, blend_n=excluded.blend_n, "
               "blend_clv_mean=excluded.blend_clv_mean, updated_at=excluded.updated_at",
               (key, 1.0, 0.0, new, n, mean, now.isoformat(timespec="seconds")))
    db.commit()
    return {"sport": key, "updated": True, "old": old, "new": new,
            "clv_mean": mean, "n": n}


def blend_board(db) -> List[dict]:
    """Текущий blend по видам спорта для дашборда/утреннего отчёта."""
    out = []
    for sp in ("NHL", "NBA", "FOOTBALL"):
        try:
            r = db.execute("SELECT blend, blend_n, blend_clv_mean FROM "
                           "calibration_params WHERE sport=?", (sp,)).fetchone()
        except sqlite3.OperationalError:
            r = None
        out.append({"sport": sp,
                    "blend": float(r["blend"]) if r and r["blend"] is not None
                    else BLEND_DEFAULT,
                    "n": (r["blend_n"] or 0) if r else 0,
                    "clv_mean": r["blend_clv_mean"] if r else None})
    return out


def blend_hockey(v) -> None:
    """Мнение модели NHL против Shin-линии того же исхода (b.prob):
    b.model и ключи v.model смешиваются с весом get_blend('NHL').
    Честная линия и EV не трогаются; w=1.0 — текущее поведение (no-op)."""
    if not enabled():
        return
    w = get_blend("NHL")
    if w >= 1.0:
        return
    try:
        m = v.model
        for b in v.bets:
            if b.model is None or b.prob is None or not b.key:
                continue
            bm = w * b.model + (1 - w) * b.prob
            b.model = bm
            k = b.key
            if k[0] == "ml":
                m[f"ml_{k[1]}"] = bm
            elif k[0] == "totals" and k[1] == "over":
                m[f"over_{float(k[2]):g}"] = bm
            elif k[0] == "spreads":
                m[f"pl_{k[1]}_{'m15' if float(k[2]) < 0 else 'p15'}"] = bm
            elif k[0] == "reg1x2":
                m[{"home": "reg_home", "draw": "reg_tie",
                   "away": "reg_away"}[k[1]]] = bm
    except Exception as e:
        print(f"blend hockey: {e}")


def blend_basketball(v) -> None:
    """p_home NBA смешивается с Shin ml-линией; margin пересчитывается,
    чтобы p_cover/p_over сдвинулись согласованно (как apply_basketball)."""
    if not enabled():
        return
    w = get_blend("NBA")
    if w >= 1.0:
        return
    try:
        from statistics import NormalDist
        m = v.model
        mp = (v.line.get("ml") or {}).get("home")
        if mp is None:
            return
        p = w * m["p_home"] + (1 - w) * mp
        m["p_home"] = p
        m["margin"] = m["sigma"] * NormalDist().inv_cdf(min(max(p, 1e-6), 1 - 1e-6))
    except Exception as e:
        print(f"blend basketball: {e}")
