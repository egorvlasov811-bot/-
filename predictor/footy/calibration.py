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
BLEND_DEFAULT = 1.0        # дефолт при пустой таблице: нет данных = чистая модель
# коридор обновлений [0.3, 1.0]: модель не исчезает, но может вернуть вес
# при подтверждённом CLV; верх 1.0 = сид NHL/NBA не схлопывается первым шагом
BLEND_MIN = float(os.environ.get("FOOTY_BLEND_MIN", "0.3"))
BLEND_MAX = float(os.environ.get("FOOTY_BLEND_MAX", "1.0"))
BLEND_RANGE = (BLEND_MIN, BLEND_MAX)
# детерминированный blend (20.12, вариант А): функция ОТ ДАННЫХ (clv_mean, n),
# а не от числа прогонов settle — повтор на том же наборе даёт тот же вес
BLEND_SIGMOID_K = 10.0     # крутизна sigmoid вокруг clv_mean=0
BLEND_TRUST_N = 30         # n, при котором доверие данным = 0.5 (малое n → к сиду)
BLEND_MIN_N = 10           # меньше ставок — шум, не обновляем
BLEND_WINDOW = 30          # rolling-окно CLV (последние ставки)
# сид текущими эффективными весами модели: NHL/NBA blend сегодня нет (1.0),
# football — MARKET_WEIGHT 0.9 рынка = 0.1 модели; поведение не меняется
# до первого CLV-обновления с n≥10 (вес ползёт от сида внутри [0.3, 1.0])
# NHL 0.7 с 20.12 (было 1.0): все счета песочницы NHL в минусе, модель не
# калибрована — 30% веса рынку; выученные строки (blend_n > 0) не сбрасываются
SEED_BLEND = {"NHL": 0.7, "NBA": 1.0, "KHL": 1.0, "FOOTBALL": 0.1}
# специфичные сиды (19.12): winrate real_bets home_over 6/7 vs away_over 2/5;
# regsp — высокая доля OT, наблюдаем с весом 0.8. side=None = весь рынок.
SEED_MARKET_BLEND = {("NHL", "team", "home_over"): 1.0,
                     ("NHL", "team", "away_over"): 0.7,
                     ("NBA", "team", "home_over"): 1.0,
                     ("NHL", "regsp", None): 0.8}
# периодные рынки (22.12): доверие rolling-модели снижено до 0.5 — модель
# системно переоценивает периоды (EV+40…65% при winrate ~50%); остальной
# вес смеси — рыночной fair. Читается vbank.record_us/_migrate_period_blend.
PERIOD_SEED = 0.5
for _m in ("totals_p1", "totals_p2", "totals_p3", "team_totals_p1",
           "team_totals_p2", "spreads_p1", "spreads_p2",
           "ptot", "pteam", "pspread"):
    SEED_MARKET_BLEND[("NHL", _m, None)] = PERIOD_SEED
_SPORT_ALIAS = {"HOCKEY": "NHL", "BASKETBALL": "NBA", "SOCCER": "FOOTBALL"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS calibration_params (
  sport TEXT NOT NULL, a REAL NOT NULL, b REAL NOT NULL,
  n INTEGER NOT NULL, clv_mean REAL, max_shift_pp REAL, updated_at TEXT,
  blend REAL, blend_n INTEGER, blend_clv_mean REAL,
  market TEXT, side TEXT
);
"""
# UNIQUE по (sport, market, side) с IFNULL: в SQLite NULL в обычном UNIQUE
# не конфликтует сам с собой, sport-level строк стало бы несколько
_UNIQUE_IDX = ("CREATE UNIQUE INDEX IF NOT EXISTS calibration_params_unique "
               "ON calibration_params(sport, IFNULL(market,''), IFNULL(side,''))")


def enabled() -> bool:
    return os.environ.get("FOOTY_ADAPTIVE_CALIBRATION", "1") != "0"


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    from . import journal
    db = journal.connect(path or journal.DEFAULT_DB)
    _ensure(db)
    return db


def _ensure(db: sqlite3.Connection) -> None:
    db.executescript(SCHEMA)
    _migrate_market_side(db)
    _ensure_blend_cols(db)
    _migrate_blend(db)


def _migrate_market_side(db: sqlite3.Connection) -> None:
    """Переход со sport PRIMARY KEY на (sport, market, side): rebuild таблицы
    один раз (SQLite не умеет DROP PRIMARY KEY), старые строки → sport-level
    fallback. Сиды специфичных строк — только отсутствующие (steady-state
    без записи: иначе WAL write-lock внутри чужой транзакции)."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(calibration_params)")}
    if "market" not in cols:
        db.executescript("""
            CREATE TABLE calibration_params_ms (
              sport TEXT NOT NULL, a REAL NOT NULL, b REAL NOT NULL,
              n INTEGER NOT NULL, clv_mean REAL, max_shift_pp REAL, updated_at TEXT,
              blend REAL, blend_n INTEGER, blend_clv_mean REAL,
              market TEXT, side TEXT
            );
            INSERT INTO calibration_params_ms
              SELECT sport, a, b, n, clv_mean, max_shift_pp, updated_at,
                     blend, blend_n, blend_clv_mean, NULL, NULL
              FROM calibration_params;
            DROP TABLE calibration_params;
            ALTER TABLE calibration_params_ms RENAME TO calibration_params;
        """)
    db.execute(_UNIQUE_IDX)
    have = {(r[0], r[1], r[2]) for r in db.execute(
        "SELECT sport, market, side FROM calibration_params")}
    missing = [(sp, m, s, w) for (sp, m, s), w in SEED_MARKET_BLEND.items()
               if (sp, m, s) not in have]
    if missing:
        db.executemany("INSERT OR IGNORE INTO calibration_params "
                       "(sport, a, b, n, blend, market, side) VALUES (?,?,?,0,?,?,?)",
                       [(sp, 1.0, 0.0, w, m, s) for sp, m, s, w in missing])
        db.commit()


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
    have = {r[0] for r in db.execute("SELECT sport FROM calibration_params "
                                     "WHERE market IS NULL AND side IS NULL")}
    missing = [(sp, w) for sp, w in SEED_BLEND.items() if sp not in have]
    if missing:
        db.executemany("INSERT OR IGNORE INTO calibration_params (sport, a, b, n, blend) "
                       "VALUES (?,?,?,0,?)", [(sp, 1.0, 0.0, w) for sp, w in missing])
        db.commit()
    # разовое снижение НЕвыученного сида NHL до SEED_BLEND (20.12): строки,
    # обновлявшиеся evening-settle (blend_n > 0), не трогаем
    r = db.execute("SELECT blend FROM calibration_params WHERE sport='NHL' AND "
                   "market IS NULL AND side IS NULL AND (blend_n IS NULL OR blend_n=0) "
                   "AND blend > ?", (SEED_BLEND["NHL"],)).fetchone()
    if r:
        db.execute("UPDATE calibration_params SET blend=? WHERE sport='NHL' AND "
                   "market IS NULL AND side IS NULL", (SEED_BLEND["NHL"],))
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
    _ensure(db)
    db.execute("INSERT INTO calibration_params "
               "(sport, a, b, n, clv_mean, max_shift_pp, updated_at, market, side) "
               "VALUES (?,?,?,?,?,?,?,?,?) "
               "ON CONFLICT(sport, IFNULL(market,''), IFNULL(side,'')) DO UPDATE SET "
               "a=excluded.a, b=excluded.b, n=excluded.n, "
               "clv_mean=excluded.clv_mean, max_shift_pp=excluded.max_shift_pp, "
               "updated_at=excluded.updated_at",
               (sport, a, b, len(rows), clv_mean, shift,
                now.isoformat(timespec="seconds"), None, None))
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
        r = db.execute("SELECT a, b FROM calibration_params WHERE sport=? "
                       "AND market IS NULL AND side IS NULL",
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
            row = db.execute("SELECT n FROM calibration_params WHERE sport=? "
                             "AND market IS NULL AND side IS NULL", (sp,)).fetchone()
        except sqlite3.OperationalError:
            continue
        base = row["n"] if row else 0
        if n - base >= MIN_N:
            out.append(fit(db, sp, now=now))
    return out


# ------------------------------------------------------------------ адаптивный blend
def get_blend(sport: str, db=None, market: Optional[str] = None,
              side: Optional[str] = None) -> float:
    """Вес модели в смеси с Shin-рынком. Цепочка fallback (19.12):
    (sport, market, side) → (sport, market, NULL) → (sport, NULL, NULL) →
    BLEND_DEFAULT. Старые вызовы get_blend(sport) живут через sport-level."""
    db = db or connect()
    key = _sport_key(sport)
    levels = []
    if market is not None or side is not None:
        levels.append((market, side))
    if market is not None:
        levels.append((market, None))
    levels.append((None, None))
    try:
        for m, s in levels:
            r = db.execute("SELECT blend FROM calibration_params "
                           "WHERE sport=? AND market IS ? AND side IS ?",
                           (key, m, s)).fetchone()
            if r and r["blend"] is not None:
                return float(r["blend"])
    except sqlite3.OperationalError:
        return BLEND_DEFAULT
    return BLEND_DEFAULT


def update_calibration(sport: str, clv_values: List[float], db=None,
                       now: Optional[datetime] = None,
                       market: Optional[str] = None,
                       side: Optional[str] = None) -> dict:
    """blend_new = blend_from_data(seed, clv_mean, n) — детерминированная
    функция данных (идемпотентна при повторных settle): отрицательный CLV
    снижает вес модели (больше доверия рынку), положительный — повышает.
    n < BLEND_MIN_N → без обновления (шум малой выборки).
    market/side=None обновляет sport-level fallback, иначе — свою строку."""
    now = now or datetime.now(timezone.utc)
    key = _sport_key(sport)
    vals = [float(v) for v in clv_values if v is not None]
    n = len(vals)
    if n < BLEND_MIN_N:
        return {"sport": key, "market": market, "side": side,
                "updated": False, "n": n,
                "reason": f"мало данных: n={n} < {BLEND_MIN_N}"}
    mean = sum(vals) / n
    db = db or connect()
    _ensure(db)      # соединение могло прийти без таблицы/миграции (settle)
    old = get_blend(key, db, market, side)
    new = blend_from_data(_seed_for(key, market, side), mean, n)
    db.execute("INSERT INTO calibration_params "
               "(sport, a, b, n, blend, blend_n, blend_clv_mean, updated_at, "
               "market, side) VALUES (?,?,?,?,?,?,?,?,?,?) "
               "ON CONFLICT(sport, IFNULL(market,''), IFNULL(side,'')) DO UPDATE SET "
               "blend=excluded.blend, blend_n=excluded.blend_n, "
               "blend_clv_mean=excluded.blend_clv_mean, updated_at=excluded.updated_at",
               (key, 1.0, 0.0, 0, new, n, mean, now.isoformat(timespec="seconds"),
                market, side))
    db.commit()
    return {"sport": key, "market": market, "side": side,
            "updated": True, "old": old, "new": new, "clv_mean": mean, "n": n}


def _seed_for(key: str, market, side) -> float:
    if market is not None or side is not None:
        for s in (side, None):      # специфичный сид, затем market-level (regsp, None)
            v = SEED_MARKET_BLEND.get((key, market, s))
            if v is not None:
                return v
    return SEED_BLEND.get(key, BLEND_DEFAULT)


def blend_from_data(seed: float, clv_mean: float, n: int) -> float:
    """Детерминированный blend: target = середина коридора через sigmoid
    (K·clv_mean) (монотонна по CLV: минус → к BLEND_MIN, плюс → к BLEND_MAX);
    доверие trust = n/(n+BLEND_TRUST_N) тянет результат к сиду при малом n.
    Повторный вызов с теми же (seed, clv_mean, n) даёт тот же blend."""
    target = BLEND_RANGE[0] + (BLEND_RANGE[1] - BLEND_RANGE[0]) / (
        1.0 + math.exp(-BLEND_SIGMOID_K * clv_mean))
    trust = n / (n + BLEND_TRUST_N)
    return min(max(seed + (target - seed) * trust, BLEND_RANGE[0]), BLEND_RANGE[1])


def blend_board(db) -> List[dict]:
    """Текущий blend по видам спорта для дашборда/утреннего отчёта."""
    out = []
    for sp in ("NHL", "NBA", "FOOTBALL"):
        try:
            r = db.execute("SELECT blend, blend_n, blend_clv_mean FROM "
                           "calibration_params WHERE sport=? "
                           "AND market IS NULL AND side IS NULL", (sp,)).fetchone()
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
    b.model и ключи v.model смешиваются с весом своей ноги
    get_blend('NHL', market, side) (fallback market-level → sport-level).
    Честная линия и EV не трогаются; w=1.0 — текущее поведение (no-op)."""
    if not enabled():
        return
    try:
        db = connect()
        m = v.model
        for b in v.bets:
            if b.model is None or b.prob is None or not b.key:
                continue
            w = get_blend("NHL", db, b.key[0], b.key[1])   # вес своей ноги
            if w >= 1.0:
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
    чтобы p_cover/p_over сдвинулись согласованно (как apply_basketball).
    Вес sport-level: p_home — глобальное мнение модели, кормящее все рынки,
    контекста конкретной ноги здесь нет."""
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
