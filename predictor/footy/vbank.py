"""Виртуальный банк footy: 10 000 → 100 000 без денег, ставки на выбор бота.

Как ставит (на каждом разборе матча с линией российских контор — карточка,
сборка дня, дайджест; лишних кредитов не тратит):
  1. кандидаты записываются с шансом 45–90% (обучение и «Песок»);
  2. шанс правится по ОБУЧЕНИЮ: в каждом сегменте «рынок × шанс» сравнивается,
     сколько ставок зашло и сколько обещали (все рассчитанные советы, бумажные
     и банковские ставки), со сглаживанием к 1 (PRIOR ожидаемых заходов);
  3. «Песок» (виртуальные ставки) — фильтр институциональной схемы:
     EV ≥ 3%, edge ≥ 3 п.п., вероятность ≥ 60%; потолка кэфа нет,
     общие тоталы не исключены; одинар — лучший кандидат матча,
     экспресс 2–3 ноги из разных матчей — если всё вместе ≥ EXPRESS_EV
     (у экспресса маржа перемножается);
  4. «Премиум» — отдельный счёт: ноги ≥ 80% по цене не ниже честной,
     окно сверки T-60…T-10 минут до старта, сумма — ¼ Келли;
  5. сумма — четверть Келли от свободного банка с жёсткими потолками:
     одинар ≤ 0.7% банка, двойник ≤ 0.5%, тройник ≤ 0.3%.
СТОП после 2 лузов действует только в value-контуре (рекомендации под
реальные деньги); банк и премиум — виртуальные, лузы их не останавливают.
Ставки — купоны source='bank' в общем архиве: рассчитываются тем же
picks.grade, банк = старт + выигрыши − ставки. Один матч — одна ставка в день.

Отчёт (render) — 2 раза в неделю в утреннем дайджесте (пн и чт) и по /bank.
Выключить: FOOTY_BANK='' (тесты так и делают).
"""

from __future__ import annotations

import html
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

START = 10000.0
TARGET = 100000.0
KELLY = 0.25                # алиас для совместимости; расчёт — stake.KELLY_F
MAX_SHARE = 0.05             # абсолютный аварийный потолок; рабочие — ниже
SINGLE_MAX_SHARE = 0.007     # одинар: ¼ Келли, но не больше 0.7% банка (норма 0.5–0.7%)
MIN_STAKE = 30.0             # 0.3% от стартовых 10 000 = 30 (тройник); меньше не ставим
MIN_EV = 0.05          # «Песок»: одинар от +5% ожидания (18.12: было 0.03)
# sport-specific порог: NHL 8% (20.12) → 5% (22.12, при 8% strategy давал 0
# ставок); остальные спорты — на текущем MIN_EV
SPORT_MIN_EV = {"hockey": 0.05, "basketball": MIN_EV, "football": MIN_EV}
# NHL: фиксированный стейк 1% банка вместо Келли (20.12): Келли перекашивал
# стейки в фаворитов 1.1-1.3 при отрицательном ROI контура
USE_FLAT_STAKE_FOR = ["hockey"]
FLAT_STAKE_PCT = 0.01
EXPRESS_EV = 0.06
PRIOR = 15.0                 # сглаживание обучения: столько «ожидаемых» заходов
P_LO, P_HI = 0.45, 0.90      # запись кандидатов (обучение); ставки — по SAND_*
SAND_P, SAND_EDGE = 0.60, 0.03    # фильтр «Песка»: шанс ≥60%, edge ≥3 п.п.
                                  # общие тоталы не исключены
SAND_MIN_ODDS = float(os.environ.get("FOOTY_SAND_MIN_ODDS", "1.3"))
# sport-specific пол кэфа (20.12): NHL 1.4 — на 1.1-1.3 маржа съедает edge;
# остальные спорты — текущий SAND_MIN_ODDS
SPORT_MIN_ODDS = {"hockey": 1.4, "basketball": SAND_MIN_ODDS,
                  "football": SAND_MIN_ODDS}
# песочница: кэф >= 1.3, EV >= 5%; премиум: кэф >= 1.25, p >= 80%, EV > 0
REPORT_DAYS = (0, 3)         # пн, чт
# футбол в контурах со ставками: только Лига Чемпионов и топ-5 лиг
FOOTBALL_VALUE_LEAGUES = ("champions", "лига чемпионов", "premier league",
                          "la liga", "bundesliga", "serie a", "ligue 1")
PREMIUM_START = 10000.0      # премиум-контур: отдельный счёт, ноги от 80%
PREMIUM_MIN_P = 0.80         # 18.12: возвращён к 0.80 (днём был снижен до 0.75)
PERIOD_MARKET_SUFFIXES = ("_p1", "_p2", "_p3", "_h1", "_h2",
                          "_q1", "_q2", "_q3", "_q4")
PERIOD_LABEL_WORDS = ("период", "половин", "четверт")


def is_period_market(market: str = "", label: str = "", key=None) -> bool:
    """Периодный рынок (19.12): суффиксы ключа _p1…_q4, периодные ключи
    ptot/pteam/pspread или слова «период/половина/четверть» в названии ноги.
    Такие ноги исключены из премиум-отбора до калибровки модели; справка,
    бэктест и песочница их не теряют."""
    m = market or ""
    if any(s in m for s in PERIOD_MARKET_SUFFIXES):
        return True
    k0 = (key[0] if key else "") or ""
    if any(s in k0 for s in PERIOD_MARKET_SUFFIXES) or k0 in ("ptot", "pteam", "pspread"):
        return True
    return any(w in (label or "") for w in PERIOD_LABEL_WORDS)


def _cand_period(r) -> bool:
    ref = json.loads(r.get("ref") or "{}")
    return is_period_market(ref.get("market", ""), r.get("bet", ""), ref.get("key"))


PERIOD_BLEND = float(os.environ.get("FOOTY_PERIOD_BLEND", "0.5"))
# 22.12: доверие периодной rolling-модели снижено — padj периодных ног есть
# микс модельной оценки и рыночной fair (остальной вес — рынку). Вес читается
# из calibration_params (сид периодных рынков 0.5), PERIOD_BLEND — fallback.


def _period_weight(db, sport: str, market: str) -> float:
    from . import calibration
    try:
        calibration._ensure(db)
        return calibration.get_blend(sport, db, market)
    except Exception:
        return PERIOD_BLEND
PREMIUM_MIN_ODDS = float(os.environ.get("FOOTY_PREMIUM_MIN_ODDS", "1.25"))
# 18.12: микро-кэфы 1.09–1.12 не интересны премиуму/пре-премиуму; на одинары
# «Песка» и ordinary preliminary не действует
PREMIUM_T = (10, 60)         # окно сверки: от T-60 до T-10 минут до старта
# сумма — ¼ Келли (stake_for): одинар ≤ 0.7%, двойник ≤ 0.5% банка

SCHEMA = """
CREATE TABLE IF NOT EXISTS vbank_cands (
  day TEXT, kickoff TEXT, competition TEXT, home TEXT, away TEXT, bet TEXT, grp TEXT,
  sport TEXT DEFAULT 'football',
  prob REAL, padj REAL, price REAL, book TEXT, ev REAL, used INTEGER DEFAULT 0,
  src TEXT DEFAULT 'ru',        -- 'ru' — цена Пари/Фонбет; 'best' — лучшая цена контор
  anomaly INTEGER DEFAULT 0,    -- Пари отклоняется от консенсуса 3+ us-БК >2%
  overheated INTEGER DEFAULT 0, -- тень: перегретая атака периодной ноги (не гейт)
  PRIMARY KEY (day, home, away, bet, src)
);
CREATE TABLE IF NOT EXISTS vbank_reports (ts TEXT, bank REAL);
CREATE TABLE IF NOT EXISTS vbank_joint (
  day TEXT, home TEXT, away TEXT, bet_a TEXT, bet_b TEXT,
  joint REAL, ts TEXT,
  PRIMARY KEY (day, home, away, bet_a, bet_b)
);
CREATE TABLE IF NOT EXISTS price_corridors (
  market TEXT, side TEXT, min_odds REAL, max_odds REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS price_corridors_unique
  ON price_corridors(market, IFNULL(side,''));
"""

# динамические коридоры цен по типу ставки (19.12, сравнение с внешней моделью)
SEED_CORRIDORS = [("regsp", None, 1.40, 1.78), ("ml", None, 1.25, 1.60),
                  ("team", "home_over", 1.25, 1.65),
                  ("team", "away_over", 1.25, 1.65),
                  ("regtot", None, 1.25, 1.50)]


def _migrate_corridors(db) -> None:
    have = {(r[0], r[1]) for r in db.execute("SELECT market, side FROM price_corridors")}
    missing = [r for r in SEED_CORRIDORS if (r[0], r[1]) not in have]
    if missing:
        db.executemany("INSERT OR IGNORE INTO price_corridors "
                       "(market, side, min_odds, max_odds) VALUES (?,?,?,?)", missing)
        db.commit()


def corridor_bounds(market, side, db=None):
    """(min, max) коридора: точный (market, side), иначе (market, NULL);
    нет строки → (None, None) — коридор для рынка не задан."""
    db = db or connect()
    try:
        for s in (side, None):
            r = db.execute("SELECT min_odds, max_odds FROM price_corridors "
                           "WHERE market=? AND side IS ?", (market, s)).fetchone()
            if r:
                return r["min_odds"], r["max_odds"]
    except sqlite3.OperationalError:
        pass                      # соединение без схемы vbank — коридора нет
    return None, None


def check_price_corridor(market, side, price, db=None) -> bool:
    """Цена внутри коридора рынка; коридор не задан или цены нет → True."""
    lo, hi = corridor_bounds(market, side, db)
    if lo is None or price is None:
        return True
    return lo <= price <= hi


PRICE_GLUE = (1.20, 1.58)     # 🧩 клей — базовый купон
PRICE_CORE = (1.40, 2.15)     # 💪 несущая — только при EV ≥ +6%
CORE_MIN_EV = 0.06


def get_price_role(price, ev=None, market=None) -> str:
    """Ценовая роль ноги для ОТОБРАЖЕНИЯ (спека 21.12): клей 1.20–1.58,
    несущая 1.40–2.15 при EV≥+6%, иначе пустая строка. Пересечение зон
    1.40–1.58 отдаётся клею (порядок if/elif спеки). market зарезервирован
    под будущие per-market роли. Гейты отбора не трогает.
    Отступление от спеки: сигнатура (price, market) не позволяла вычислить
    условие EV — ev добавлен вторым аргументом."""
    if price is None:
        return ""
    if PRICE_GLUE[0] <= price <= PRICE_GLUE[1]:
        return "🧩клей"
    if (PRICE_CORE[0] <= price <= PRICE_CORE[1]
            and ev is not None and ev >= CORE_MIN_EV):
        return "💪несущая"
    return ""


def is_fatigued(b2b_flag, travel_km) -> bool:
    """B2B + перелёт > 1000 км, либо перелёт > 2000 км без B2B (shadow)."""
    km = travel_km or 0.0
    return bool((b2b_flag or 0) == 1 and km > 1000) or km > 2000


def is_stopping_team(losing_streak) -> bool:
    """Стоп-команда: ≥3 поражений подряд (shadow-предупреждение, не гейт)."""
    return (losing_streak or 0) >= 3


FACT_CONF_MULT = 0.9   # вратарь не confirmed: −10% confidence (спека 22.12)


def _backed_team(c) -> Optional[str]:
    """Команда, на которую ставит нога: ИТБ/ИТМ — своя сторона, ml/фора/
    reg1x2 — home/away; общие тоталы и ничья — None (фильтр не применяется)."""
    market, side, _ = _cand_key(c)
    market = market or ""
    if market.startswith("team_totals") or market == "team":
        s = (side or "").split("_")[0]
        return {"team1": "home", "team2": "away",
                "home": "home", "away": "away"}.get(s)
    return side if side in ("home", "away") else None


def check_fact_filters(db, home: str, away: str, backed: Optional[str] = None,
                       now: Optional[datetime] = None, sport: str = "hockey"):
    """Fact-check гейты отбора (спека 22.12, premium/strategy, NHL+NBA):
    B2B+travel>1000 (или >2000 без B2B) и серия≥3 — не ставить на команду;
    вратарь не confirmed — confidence ×0.9 (только NHL). Для NBA travel_km не
    собирается, поэтому усталость = B2B сам по себе. Возвращает (ok, reason,
    conf). Shadow-контур эти фильтры не применяет."""
    from . import team_form
    if not backed:
        return True, "", 1.0
    now = now or _now()
    nba = (sport or "").lower() in ("basketball", "nba")
    team = home if backed == "home" else away
    try:
        f = (team_form.latest_nba(db, team, now) if nba
             else team_form.latest(db, team, now))
    except Exception:
        f = None
    if not f:
        return True, "", 1.0
    b2b = (f.get("b2b_flag") or 0) == 1
    km = f.get("travel_km") or 0.0
    fat = b2b if nba else is_fatigued(b2b, km)   # NBA: travel недоступен
    if fat:
        reason = (f"B2B+travel {km:.0f}км" if (b2b and km > 1000)
                  else ("B2B" if b2b else f"travel {km:.0f}км"))
        return False, reason, 1.0
    if is_stopping_team(f.get("losing_streak")):
        return False, f"серия {f['losing_streak']} поражений", 1.0
    conf = 1.0
    if not nba and (f.get("goalie_status") or "unknown") != "confirmed":
        conf = FACT_CONF_MULT
    return True, "", conf


def _apply_fact(db, cands: List[dict], now) -> None:
    """Fact-гейты ДО отбора (22.12): блокирует усталые/серийные ноги NHL/NBA и
    снижает padj/EV при неподтверждённом вратаре (NHL). Только отображение/
    отбор — записанные cands и shadow не меняются."""
    for c in cands:
        c["fact_blocked"] = False
        sport = c.get("sport") or "football"
        if sport not in ("hockey", "basketball"):
            continue
        ok, reason, conf = check_fact_filters(
            db, c["home"], c["away"], _backed_team(c), now, sport=sport)
        if not ok:
            c["fact_blocked"] = True
            c["fact_reason"] = reason
        # вратарский conf применяется ОТДЕЛЬНО через _goalie_gate (strategy),
        # чтобы premium-контур жил по своим гейтам и не было двойного реза


GOALIE_HIGH_EV = 0.15
GOALIE_MULT_PROJECTED_HIGH = 0.80   # projected + EV>=15% — сильнее режем
GOALIE_MULT_UNKNOWN = 0.85


def _goalie_gate(db, c: dict, now: Optional[datetime] = None):
    """Дифференцированный projected-гейт NHL strategy (спека 24.12):
    confirmed→1.0; projected+EV>=0.15→0.80; projected+EV<0.15→0.9;
    unknown→0.85; out→жёсткий блок. Возвращает (mult, block, goalie).
    NBA/premium не трогаются (premium читает исходные padj/ev)."""
    from . import team_form
    if (c.get("sport") or "football") != "hockey":
        return 1.0, False, None
    backed = _backed_team(c)
    if not backed:
        return 1.0, False, None
    team = c["home"] if backed == "home" else c["away"]
    try:
        f = team_form.latest(db, team, now or _now())
    except Exception:
        f = None
    if not f:
        return 1.0, False, None
    gs = f.get("goalie_status") or "unknown"
    goalie = f.get("goalie")
    if gs == "confirmed":
        return 1.0, False, goalie
    if gs == "out":
        return 1.0, True, goalie
    if gs == "projected":
        mult = (GOALIE_MULT_PROJECTED_HIGH if (c.get("ev") or 0) >= GOALIE_HIGH_EV
                else FACT_CONF_MULT)
    else:
        mult = GOALIE_MULT_UNKNOWN
    return mult, False, goalie


def _update_goalie_gate(db, day: str) -> None:
    """Пересчёт strategy-EV под вратаря ОДИН раз (ref.goalie_gate-маркер):
    g_padj/g_ev кладутся в ref, исходные padj/ev (premium) не меняются;
    floor g_ev>=0. Повторный вызов не ставит двойной множитель."""
    try:
        rows = db.execute("SELECT rowid AS rid, sport, home, away, price, padj, ev, ref "
                          "FROM vbank_cands WHERE day=? AND src='ru'",
                          (day,)).fetchall()
    except sqlite3.Error:
        return
    for r in rows:
        ref = json.loads(r["ref"] or "{}")
        if ref.get("goalie_gate") is not None:
            continue                       # идемпотентность
        mult, block, goalie = _goalie_gate(db, dict(r))
        if block:
            ref["goalie_gate"] = "out"
        else:
            ref["goalie_gate"] = mult
            if mult < 1.0:
                gp = (r["padj"] or 0.0) * mult
                ref["g_padj"] = gp
                ref["g_ev"] = max(0.0, gp * (r["price"] or 0.0) - 1)
        if goalie:
            ref["goalie_name"] = goalie
        db.execute("UPDATE vbank_cands SET ref=? WHERE rowid=?",
                   (json.dumps(ref), r["rid"]))
    db.commit()


def _cand_key(c):
    ref = json.loads(c.get("ref") or "{}")
    k = ref.get("key") or []
    # extra-ноги хранят market/side/point прямо в ref (без key)
    return (ref.get("market") or (k[0] if k else ""),
            k[1] if len(k) > 1 else ref.get("side", ""),
            k[2] if len(k) > 2 else ref.get("point", ""))


def enabled() -> bool:
    return bool(os.environ.get("FOOTY_BANK", "1"))


def connect(path: Optional[str] = None):
    from . import picks
    db = picks.connect(path)
    db.executescript(SCHEMA)
    _migrate(db)
    _migrate_corridors(db)
    _migrate_period_blend(db)
    return db


def _migrate(db) -> None:
    cols = {r[1] for r in db.execute("PRAGMA table_info(vbank_cands)")}
    if "src" not in cols:
        # пересборка: ключ теперь (day, home, away, bet, src) — рядом живут
        # кандидаты по цене Пари и по лучшей цене контор
        db.execute("ALTER TABLE vbank_cands RENAME TO vbank_cands_old")
        db.executescript(SCHEMA)
        ncols = {r[1] for r in db.execute("PRAGMA table_info(vbank_cands)")}
        for c, t in (("sport", "TEXT DEFAULT 'football'"), ("ref", "TEXT"), ("ts", "TEXT"),
                     ("alerted", "REAL"), ("q0", "REAL"), ("qbook", "TEXT"),
                     ("best_price", "TEXT"), ("anomaly", "INTEGER DEFAULT 0"), ("overheated", "INTEGER DEFAULT 0")):
            if c not in ncols:
                db.execute(f"ALTER TABLE vbank_cands ADD COLUMN {c} {t}")
        ocols = {r[1] for r in db.execute("PRAGMA table_info(vbank_cands_old)")}
        for c, t in (("sport", "TEXT DEFAULT 'football'"), ("ref", "TEXT"), ("ts", "TEXT"),
                     ("alerted", "REAL"), ("q0", "REAL"), ("qbook", "TEXT"),
                     ("best_price", "TEXT"), ("anomaly", "INTEGER DEFAULT 0"), ("overheated", "INTEGER DEFAULT 0")):
            if c not in ocols:
                db.execute(f"ALTER TABLE vbank_cands_old ADD COLUMN {c} {t}")
        db.execute("INSERT OR IGNORE INTO vbank_cands (day, kickoff, competition, home, "
                   "away, bet, grp, sport, prob, padj, price, book, ev, used, ref, ts, "
                   "q0, qbook) SELECT day, kickoff, competition, home, away, bet, grp, "
                   "sport, prob, padj, price, book, ev, used, ref, ts, q0, qbook "
                   "FROM vbank_cands_old")
        db.execute("DROP TABLE vbank_cands_old")
        db.commit()
        cols = {r[1] for r in db.execute("PRAGMA table_info(vbank_cands)")}
    for c, t in (("sport", "TEXT DEFAULT 'football'"), ("ref", "TEXT"), ("ts", "TEXT"),
                 ("alerted", "REAL"), ("q0", "REAL"), ("qbook", "TEXT"),
                 ("best_price", "TEXT"), ("anomaly", "INTEGER DEFAULT 0"), ("overheated", "INTEGER DEFAULT 0")):
        if c not in cols:   # ref — как найти этот исход в линии конторы (для watch)
            db.execute(f"ALTER TABLE vbank_cands ADD COLUMN {c} {t}")
    db.commit()


def _migrate_period_blend(db) -> None:
    """Разово (22.12): уже записанные used=0 периодные cands пересчитываются
    с миксом rolling/fair PERIOD_BLEND тем же adjust(), что и record_us —
    иначе борд показывал бы старый завышенный EV до ближайшего снимка.
    Маркер ref.pblend делает пересчёт идемпотентным; used=1 не трогаем."""
    todo = []
    for r in db.execute("SELECT rowid AS rid, sport, grp, prob, padj, price, ref "
                        "FROM vbank_cands WHERE used=0 AND src='ru'").fetchall():
        try:
            ref = json.loads(r["ref"] or "{}")
        except (TypeError, ValueError):
            continue
        if ref.get("k") != "extra" or ref.get("pblend") is not None:
            continue
        adj = (ref.get("rolling") or {}).get("adj")
        if adj is None or not r["prob"] or not r["padj"]:
            continue
        if not is_period_market(ref.get("market", ""), ""):
            continue
        todo.append((r, ref, adj))
    if not todo:
        return
    seg = learn(db)
    for r, ref, adj in todo:
        w = _period_weight(db, r["sport"], ref.get("market", ""))
        p_in = w * adj + (1 - w) * r["prob"]
        pa = adjust(p_in, r["grp"], seg, r["sport"])
        ref["pblend"] = w
        db.execute("UPDATE vbank_cands SET padj=?, ev=?, ref=? WHERE rowid=?",
                   (pa, pa * (r["price"] or 0) - 1, json.dumps(ref), r["rid"]))
    db.commit()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ обучение
def bucket(p: float) -> str:
    return "<55" if p < 0.55 else "55-70" if p < 0.70 else "70+"


def learn(db) -> Dict[Tuple[str, str], dict]:
    """{(спорт, рынок, корзина шанса): {n, won, exp, k}} — k = во сколько раз реальный
    заход отличается от обещанного (сглажено к 1)."""
    rows = db.execute("SELECT sport, grp, prob, result FROM picks WHERE source IN "
                      "('footy','paper','bank') AND prob IS NOT NULL AND result IN (0, 1)"
                      ).fetchall()
    seg: Dict[Tuple[str, str], dict] = {}
    for r in rows:
        s = seg.setdefault((r["sport"] or "football", r["grp"], bucket(r["prob"])),
                           {"n": 0, "won": 0.0, "exp": 0.0})
        s["n"] += 1
        s["won"] += r["result"]
        s["exp"] += r["prob"]
    for s in seg.values():
        s["k"] = (s["won"] + PRIOR) / (s["exp"] + PRIOR)
    return seg


def adjust(p: float, grp: str, seg: dict, sport: str = "football") -> float:
    s = seg.get((sport, grp, bucket(p)))
    return min(0.97, p * s["k"]) if s else p


def _upsert_cand(db, row, src: str) -> None:
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts, q0, qbook, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
               "ON CONFLICT(day, home, away, bet, src) DO UPDATE SET prob=excluded.prob, "
               "padj=excluded.padj, price=excluded.price, book=excluded.book, "
               "ev=excluded.ev, ref=excluded.ref, ts=excluded.ts, q0=excluded.q0, "
               "qbook=excluded.qbook WHERE used=0", row + (src,))


# ------------------------------------------------------------------ банк
def state(db) -> dict:
    cs = db.execute("SELECT * FROM coupons WHERE source='bank' "
                    "AND note NOT IN ('premium','premium_sgp')").fetchall()
    settled = [c for c in cs if c["result"] is not None]
    pending = [c for c in cs if c["result"] is None]
    bank = START + sum((c["payout"] or 0) - c["stake"] for c in settled)
    locked = sum(c["stake"] for c in pending)
    return {"bank": bank, "free": bank - locked, "locked": locked,
            "settled": settled, "pending": pending}


def stake_for(p: float, price: float, free: float, bank: float,
              cap: float = SINGLE_MAX_SHARE) -> float:
    from . import stake, value_bets as vb
    # единый источник Kelly — stake.py; вызывается с СЫРЫМ p (padj/joint):
    # де-байас ≥80% применяется здесь ровно один раз, вызывающие не дублируют
    k = stake.kelly_optimal(vb.debias(p), price)
    s = min(stake.KELLY_F * k * bank, cap * bank, MAX_SHARE * bank, free)
    return float(int(s // 10 * 10)) if s >= MIN_STAKE else 0.0


# ------------------------------------------------------------------ кандидаты и ставки
def record_football(d: dict, db=None) -> int:
    """Кандидаты из разбора матча + решение по ставкам. Возвращает число новых ставок."""
    if not enabled() or not d.get("kickoff"):
        return 0
    comp = (d.get("competition") or "").lower()
    if not any(k in comp for k in FOOTBALL_VALUE_LEAGUES):
        return 0            # футбол вне ЛЧ и топ-5 лиг в контуры не берём
    from . import picks
    from .cards import card_picks, bet_name, _ru_best, consensus
    from .service import _agrees
    db = db or connect()
    db.executescript(SCHEMA)
    _migrate(db)
    cp = card_picks(d)
    if not cp["has_ru"]:
        return 0
    seg = learn(db)
    ko = d["kickoff"]
    singles: List[str] = []
    for r in cp["rows"]:
        b = _ru_best(r)
        if not b or not (P_LO <= r["prob"] <= P_HI) or not _agrees(r):
            continue
        bet = bet_name(r["label"], r.get("side"))
        grp = picks.group_of(bet)
        pa = adjust(consensus(r), grp, seg)     # оценка footy (веса по журналу) + обучение
        # повторный разбор (например, за час до матча) обновляет шанс и кэф,
        # пока ставки по кандидату нет — банк видит свежую цену
        refd = {"k": "fb", "g": r["group"], "l": r["label"], "s": r.get("side")}
        ref = json.dumps(refd, ensure_ascii=False)
        q0, qb = _q0(d.get("ru_odds") or {}, refd)
        db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
                   "grp, prob, padj, price, book, ev, ref, ts, q0, qbook) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                   "ON CONFLICT(day, home, away, bet, src) DO UPDATE SET prob=excluded.prob, "
                   "padj=excluded.padj, price=excluded.price, book=excluded.book, "
                   "ev=excluded.ev, ref=excluded.ref, ts=excluded.ts, q0=excluded.q0, "
                   "qbook=excluded.qbook WHERE used=0",
                   (ko[:10], ko, d.get("competition", ""), d["home"], d["away"], bet, grp,
                    consensus(r), pa, b[1], b[0], pa * b[1] - 1, ref, picks._now(), q0, qb))
        singles.append(bet)
    # joint для same-game пар — из той же fitted-матрицы, что и /купон (sgp)
    if len(singles) >= 2 and d.get("lambda") and d.get("1x2"):
        from itertools import combinations
        from . import coupon
        for a, b in combinations(singles, 2):
            try:
                pr = coupon.price_bet(d, coupon.parse_bet(f"{a} и {b}", d), None)
                if pr.win > 0:
                    _store_joint(db, ko[:10], d["home"], d["away"], a, b, pr.win)
            except Exception:
                continue        # неразбираемая пара — комбо по ней запрещено
    for c in cp.get("combos_all") or []:      # комбо с кэфом Марафона
        if not c.get("price") or not (P_LO <= c["prob"] <= P_HI):
            continue
        pa = adjust(c["prob"], "combo", seg)
        ref = json.dumps({"k": "combo", "code": c["bet"]}, ensure_ascii=False)
        db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
                   "grp, prob, padj, price, book, ev, ref, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                   "ON CONFLICT(day, home, away, bet, src) DO UPDATE SET prob=excluded.prob, "
                   "padj=excluded.padj, price=excluded.price, book=excluded.book, "
                   "ev=excluded.ev, ref=excluded.ref, ts=excluded.ts WHERE used=0",
                   (ko[:10], ko, d.get("competition", ""), d["home"], d["away"], c["bet"], "combo",
                    c["prob"], pa, c["price"], c["book"], pa * c["price"] - 1, ref, picks._now()))
    db.commit()
    return decide(db)


def record_us(sport: str, v, db=None) -> int:
    """НХЛ/НБА: кэф Пари/Фонбета (us_ru.attach). Средний кэф зарубежных контор
    не годится: он всегда ниже честной линии на их маржу — плюса там не бывает."""
    if not enabled():
        return 0
    from . import picks
    from .us_ru import sharp as us_sharp
    db = db or connect()
    db.executescript(SCHEMA)
    _migrate(db)
    seg = learn(db)
    from . import roles
    lroles = roles.learn_roles(db)
    g = v.game
    leg_keys: List[tuple] = []
    for b in v.bets:
        price = getattr(b, "ru", None)
        if not price or not (P_LO <= b.prob <= P_HI) or not us_sharp(v, b):
            continue
        grp = picks.group_of(b.label)
        pa = adjust(b.prob, grp, seg, sport)
        if b.key and len(b.key) > 1 and b.key[1] in ("home", "away"):
            team = g.home if b.key[1] == "home" else g.away
            pa, _ = roles.adjust_prob(pa, sport, g.home, g.away, team, lroles)
        refd = {"k": "us", "sp": sport, "key": list(b.key)}
        if sport == "hockey":       # вратари на момент разбора (см. goalies_ok)
            gl = getattr(v, "goalies", None) or (None, None)
            refd["gk"] = [x.name if x else None for x in gl]
            refd["conf"] = bool(gl[0] and gl[1] and gl[0].confirmed and gl[1].confirmed)
        ref = json.dumps(refd)
        q0, qb = _q0(getattr(v, "ru_odds", None) or {}, refd)
        _upsert_cand(db, (g.start[:10], g.start, sport.upper(), g.home, g.away, b.label,
                          grp, sport, b.prob, pa, price, b.ru_book, pa * price - 1,
                          json.dumps(refd), picks._now(), q0, qb), "ru")
        if b.key:   # справочная us-цена из сохранённых строк; в EV/гейты не входит
            from . import us_odds
            ub = us_odds.best_for_leg(db, sport, g.home, g.away, b.key[0],
                                      b.key[1] if len(b.key) > 1 else None,
                                      b.key[2] if len(b.key) > 2 else None)
            if ub:
                db.execute("UPDATE vbank_cands SET best_price=? WHERE day=? AND "
                           "home=? AND away=? AND bet=? AND src='ru'",
                           (json.dumps(ub), g.start[:10], g.home, g.away, b.label))
        if sport == "hockey" and b.key:
            leg_keys.append((b.label, tuple(b.key)))
        # (a) кандидат по лучшей цене контор: объём обучения банка, когда Пари
        # систематически ниже рынка (НБА). Отключить: FOOTY_BANK_BEST=''
        if os.environ.get("FOOTY_BANK_BEST", "1") and getattr(b, "best", None):
            _upsert_cand(db, (g.start[:10], g.start, sport.upper(), g.home, g.away,
                              b.label, grp, sport, b.prob, pa, b.best, "best",
                              pa * b.best - 1, json.dumps({**refd, "src": "best"}),
                              picks._now(), q0, qb), "best")
    # доп. рынки — прямо из extra_lines: как только запись появилась (любым
    # прогоном), песочница её учитывает. NHL — все рынки таблицы (p1/p2 пишутся
    # для всех матчей, остальные — премиум), NBA — только инд. тоталы
    # (половины/четверти нечем рассчитать: периодных счетов в базе нет)
    for leg in _extra_legs(db, g.home, g.away):
        price = leg.get("ru")
        p = leg.get("fair")
        if not price or not p or not (P_LO <= p <= P_HI):
            continue
        if sport == "basketball" and leg["market"] not in (
                "team_totals", "totals_q1", "spreads_q1"):
            continue   # halves/quarters кроме Q1 не грейлятся; Q1 с 24.12 есть
        grp = picks.group_of(leg["label"])
        from . import rolling_form
        try:   # периодные ноги: модельная оценка из rolling-окна + гейты
            est = rolling_form.leg_estimate(db, leg, g.home, g.away)
        except Exception:
            est = None
        per = is_period_market(leg["market"], leg["label"])
        p_in = est["adj"] if est else p
        w = _period_weight(db, sport, leg["market"]) if est and per else 1.0
        if est and per:
            p_in = w * p_in + (1 - w) * p
        pa = adjust(p_in, grp, seg, sport)
        refd = {"k": "extra", "sp": sport, "market": leg["market"],
                "side": leg["side"], "point": leg["point"], "rolling": est}
        if est and per:
            refd["pblend"] = w
        _upsert_cand(db, (g.start[:10], g.start, sport.upper(), g.home, g.away,
                          leg["label"], grp, sport, p, pa, price,
                          leg.get("best_book") or "pari", pa * price - 1,
                          json.dumps(refd), picks._now(), None, None), "ru")
    # joint для same-game пар НХЛ — из матрицы 60 минут с ветвлением ОТ (us_sgp)
    m60 = getattr(v, "sgp_matrix", None)
    if sport == "hockey" and m60 and len(leg_keys) >= 2:
        from itertools import combinations
        from . import us_sgp
        ot = getattr(v, "ot_home", None) or 0.52
        for (la, ka), (lb, kb) in combinations(leg_keys, 2):
            try:
                res = us_sgp.nhl_sgp(m60, ot, [ka, kb])
                if res.joint_prob > 0:
                    _store_joint(db, g.start[:10], g.home, g.away, la, lb, res.joint_prob)
            except (ValueError, KeyError):
                continue        # неподдерживаемая нога — комбо по ней запрещено
    _update_anomaly(db, g.start[:10])
    check_overheated(db, g.start[:10])
    _update_goalie_gate(db, g.start[:10])
    db.commit()
    return decide(db)


OVERHEAT_P = 0.75
OVERHEAT_EV = 0.20
OVERHEAT_DISPLAY_FACTOR = 0.7   # отображаемый EV перегретой ноги −30%


def check_overheated(db, day: str) -> int:
    """Тень-фильтр «перегретая атака» (спека 22.12, НЕ гейт): периодная
    атакующая нога (ИТБ/ТБ) с padj>=0.75 и ev>=0.20, команда которой в серии
    >=3 побед или L10>=0.7 → overheated=1. used/отбор и EV в БД не меняются;
    снижается только отображаемый EV в отчёте (OVERHEAT_DISPLAY_FACTOR)."""
    from . import team_form
    n = 0
    try:
        rows = db.execute("SELECT rowid AS rid, home, away, bet, padj, ev, ref "
                          "FROM vbank_cands WHERE day=? AND src='ru'",
                          (day,)).fetchall()
    except sqlite3.Error:
        return 0
    for r in rows:
        c = dict(r)
        hot = 0
        bet = r["bet"] or ""
        if ((r["padj"] or 0) >= OVERHEAT_P and (r["ev"] or 0) >= OVERHEAT_EV
                and ("ИТБ" in bet or "ТБ" in bet) and _cand_period(c)):
            backed = _backed_team(c)
            team = (r["home"] if backed == "home"
                    else r["away"] if backed == "away" else None)
            if team:
                try:
                    f = team_form.latest(db, team, _now())
                except Exception:
                    f = None
                if f and ((f.get("winning_streak") or 0) >= 3
                          or (f.get("win_rate_l10") or 0) >= 0.7):
                    hot = 1
        db.execute("UPDATE vbank_cands SET overheated=? WHERE rowid=?",
                   (hot, r["rid"]))
        n += hot
    db.commit()
    return n


def _update_anomaly(db, day: str) -> None:
    """Колонка anomaly (спека 22.12): Пари отклоняется от среднего кэфа 3+
    us-БК >2%. Только пометка/отображение — EV/гейты/стейки не меняются."""
    from . import us_odds
    try:
        rows = db.execute("SELECT rowid AS rid, sport, home, away, price, ref "
                          "FROM vbank_cands WHERE day=? AND src='ru'",
                          (day,)).fetchall()
    except sqlite3.Error:
        return
    for r in rows:
        m, s, p = _cand_key(dict(r))
        c = us_odds.consensus_for_leg(db, r["sport"], r["home"], r["away"], m, s, p)
        a = 1 if us_odds.check_anomaly(r["price"], c) else 0
        db.execute("UPDATE vbank_cands SET anomaly=? WHERE rowid=?", (a, r["rid"]))
    db.commit()


def _extra_legs(db, home: str, away: str) -> List[dict]:
    """Свежие ноги доп. рынков матча из extra_lines (последняя запись на исход)."""
    from . import extra_markets
    try:
        rows = db.execute(
            "SELECT market, side, point, fair, ru, best_book, start FROM extra_lines "
            "WHERE home=? AND away=? AND ru IS NOT NULL AND fair IS NOT NULL "
            "ORDER BY taken_at DESC", (home, away)).fetchall()
    except sqlite3.OperationalError:
        return []
    seen, out = set(), []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        out.append({"market": r["market"], "side": r["side"], "point": r["point"],
                    "label": extra_markets._label(r["market"], r["side"], r["point"],
                                                  home, away),
                    "fair": r["fair"], "ru": r["ru"], "best_book": r["best_book"],
                    "start": r["start"]})
    return out


def _q0(ru_odds: dict, ref: dict):
    """Вероятность исхода по линии Пари (иначе Фонбета) на момент разбора."""
    from .watch import implied
    for book in ("pari", "fonbet"):
        if book in ru_odds:
            q = implied(ru_odds[book], ref)
            if q is not None:
                return q, book
    return None, None


def _has_bet(db, home: str, away: str, day: str) -> bool:
    return db.execute("SELECT 1 FROM picks WHERE source='bank' AND home=? AND away=? "
                      "AND substr(kickoff,1,10)=?", (home, away, day)).fetchone() is not None


def _place(db, legs: List[dict], stake: float, kind: str) -> int:
    from . import picks
    price = 1.0
    for l in legs:
        price *= l["price"]
    cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                     "VALUES (?,?,?,?,?)", (picks._now(), "bank", stake, round(price, 3), kind))
    cid = cur.lastrowid
    for l in legs:
        picks.add_pick(db, source="bank", coupon_id=cid, sport=l.get("sport") or "football",
                       home=l["home"], away=l["away"],
                       kickoff=l["kickoff"], competition=l["competition"], bet=l["bet"],
                       prob=l["padj"], price=l["price"], book=l["book"], status=kind.upper())
        # used=1 только поставленной ноге и только внутри коридора (19.12):
        # раньше помечался весь матч, и ноги вне коридора утекали через комбо
        if check_price_corridor(*_cand_key(l)[:2], l["price"], db):
            db.execute("UPDATE vbank_cands SET used=1 WHERE day=? AND home=? "
                       "AND away=? AND bet=?",
                       (l["day"], l["home"], l["away"], l["bet"]))
    db.commit()
    return cid


def _store_joint(db, day: str, home: str, away: str, bet_a: str, bet_b: str,
                 joint: float) -> None:
    """Joint пары ног одного матча — из матрицы счёта на момент разбора."""
    from . import picks
    a, b = sorted((bet_a, bet_b))
    db.execute("INSERT INTO vbank_joint (day, home, away, bet_a, bet_b, joint, ts) "
               "VALUES (?,?,?,?,?,?,?) ON CONFLICT(day, home, away, bet_a, bet_b) "
               "DO UPDATE SET joint=excluded.joint, ts=excluded.ts",
               (day, home, away, a, b, joint, picks._now()))


def _joint_prob(db, day: str, home: str, away: str, bet_a: str,
                bet_b: str) -> Optional[float]:
    a, b = sorted((bet_a, bet_b))
    r = db.execute("SELECT joint FROM vbank_joint WHERE day=? AND home=? AND away=? "
                   "AND bet_a=? AND bet_b=?", (day, home, away, a, b)).fetchone()
    return r["joint"] if r else None


def _combo_prob(db, legs: List[dict]) -> float:
    """Вероятность комбо. Разные матчи — независимы, произведение корректно.
    Один матч (same-game) — только joint из матрицы счёта (vbank_joint):
    НХЛ — us_sgp (матрица 60 минут + ОТ), футбол — sgp/coupon. НБА joint-модели
    нет (разница и тотал в модели независимы, корреляции рынок не отдаёт) —
    same-game запрещён; без записанного joint тоже запрещён, как в
    express.combine_value_legs."""
    if len({(l["home"], l["away"]) for l in legs}) == len(legs):
        p = 1.0
        for l in legs:
            p *= l["padj"]
        return p
    if (legs[0].get("sport") or "football") == "basketball":
        raise ValueError("SGP НБА без joint probability запрещён")
    if len(legs) != 2:
        raise ValueError("SGP без явной joint probability запрещён")
    jp = _joint_prob(db, legs[0]["day"], legs[0]["home"], legs[0]["away"],
                     legs[0]["bet"], legs[1]["bet"])
    if jp is None or jp <= 0:
        raise ValueError("SGP без явной joint probability запрещён")
    return jp


def goalies_ok(c: dict) -> bool:
    """НХЛ: банк ставит только при подтверждённых стартовых вратарях обеих
    команд (до подтверждения линия ещё «гуляет» на новостях о вратаре)."""
    if (c.get("sport") or "football") != "hockey":
        return True
    try:
        return bool(json.loads(c.get("ref") or "{}").get("conf"))
    except ValueError:
        return False


def _nba_strategy_ok(c: dict) -> bool:
    """NBA strategy (спека 24.12): только market='totals' AND side='under' —
    ml/spreads/over дают отрицательный CLV (totals/under CLV +10.7%).
    NHL/premium/shadow не трогаются; влияет только на used=1 NBA strategy."""
    if (c.get("sport") or "football") != "basketball":
        return True
    m, s, _ = _cand_key(c)
    return m == "totals" and s == "under"


def _sand_ok(c: dict) -> bool:
    """Фильтр «Песка» (институциональная схема): EV ≥ sport-specific порога
    (NHL 5% с 22.12, остальные 5%), edge ≥ 3 п.п., вероятность ≥ 60%,
    кэф ≥ sport-specific пола (NHL 1.4, остальные SAND_MIN_ODDS).
    Общие тоталы не исключены."""
    p, price = c["padj"] or 0.0, c["price"] or 0.0
    sport = c.get("sport") or "football"
    return p >= SAND_P and price >= SPORT_MIN_ODDS.get(sport, SAND_MIN_ODDS) \
        and c["ev"] >= SPORT_MIN_EV.get(sport, MIN_EV) \
        and (p - 1 / price) >= SAND_EDGE


def _ot_correct(db, c, now, cache) -> float:
    """Фактор OT-коррекции кандидата (regsp0/regdc12): ot_rate команд из
    nhl_team_form на now; кэш на вызов. 1.0 — коррекции нет."""
    from . import team_form
    from .value import apply_ot_correction
    if (c.get("sport") or "football") != "hockey":
        return 1.0
    market, side, point = _cand_key(c)
    rates = []
    for team in (c["home"], c["away"]):
        if team not in cache:
            row = team_form.latest(db, team, now)
            cache[team] = row["ot_rate"] if row else None
        rates.append(cache[team])
    _, factor = apply_ot_correction(c["padj"], rates[0], rates[1],
                                    market, side, point)
    return factor


def _apply_ot(db, cands, now) -> None:
    """Коррекция мнения модели ДО гейтов: padj и ev пересчитываются in place."""
    cache: Dict[str, object] = {}
    for c in cands:
        f = _ot_correct(db, c, now, cache)
        if f < 1.0:
            c["padj"] = (c["padj"] or 0.0) * f
            if c["price"]:
                c["ev"] = c["padj"] * c["price"] - 1


def decide(db, now: Optional[datetime] = None, sport: Optional[str] = None) -> int:
    """Одинары «Песка» (EV ≥ MIN_EV), затем same-game двойники (только joint)
    и кросс-матч экспрессы из оставшихся плюсовых ног."""
    now = now or _now()
    st = state(db)
    if st["bank"] < MIN_STAKE:
        return 0
    raw = [dict(r) for r in db.execute(
        "SELECT * FROM vbank_cands WHERE used=0 AND kickoff > ?",
        (now.isoformat(),)).fetchall()]
    _apply_ot(db, raw, now)
    _apply_fact(db, raw, now)
    for c in raw:   # strategy-only projected-гейт из ref (premium его не читает)
        ref = json.loads(c.get("ref") or "{}")
        if ref.get("goalie_gate") == "out":
            c["goalie_blocked"] = True
        elif ref.get("g_padj") is not None:
            c["padj"] = ref["g_padj"]
            c["ev"] = ref["g_ev"]
    from . import funnel
    raw = [c for c in raw if not _has_bet(db, c["home"], c["away"], c["day"])
           and not c.get("fact_blocked") and not c.get("goalie_blocked")
           and goalies_ok(c) and (sport is None or (c.get("sport") or "football") == sport)
           and _nba_strategy_ok(c)
           and not funnel.gate_block(db, c.get("sport") or "football",
                                     *_cand_key(c)[:2])]
    cands = [c for c in raw if _sand_ok(c)
             and check_price_corridor(*_cand_key(c)[:2], c["price"], db)]
    best: Dict[tuple, dict] = {}            # лучший кандидат на матч
    for c in cands:
        k = (c["day"], c["home"], c["away"])
        if c["ev"] > 0 and (k not in best or c["ev"] > best[k]["ev"]):
            best[k] = c
    n = 0
    free = st["free"]
    rest = []
    for c in sorted(best.values(), key=lambda c: -c["ev"]):
        if c["ev"] >= MIN_EV:
            if (c.get("sport") or "football") in USE_FLAT_STAKE_FOR:
                s = float(int(st["bank"] * FLAT_STAKE_PCT // 10 * 10))
                if s < MIN_STAKE or s > free:
                    s = 0.0
            else:
                s = stake_for(c["padj"], c["price"], free, st["bank"])
            if s:
                _place(db, [c], s, "single")
                free -= s
                n += 1
                continue
        rest.append(c)
    # комбо: группировка ПО МАТЧУ. Same-game двойник — только с joint из
    # матрицы (НХЛ/футбол); НБА и пары без joint запрещены. Берём все
    # плюсовые ноги матча (не только прошедшие «Песок»): у комбо свой
    # порог EV, как у экспрессов value-контура.
    from . import express as ex
    uniq: Dict[tuple, dict] = {}
    for c in raw:
        if (c["ev"] or 0) <= 0 or _has_bet(db, c["home"], c["away"], c["day"]):
            continue
        if not check_price_corridor(*_cand_key(c)[:2], c["price"], db):
            continue                      # комбо тоже не берёт ноги вне коридора
        k = (c["day"], c["home"], c["away"], c["bet"])
        if k not in uniq or c["ev"] > uniq[k]["ev"]:
            uniq[k] = c
    by_match: Dict[tuple, List[dict]] = {}
    for c in uniq.values():
        by_match.setdefault((c["day"], c["home"], c["away"]), []).append(c)
    for ls in by_match.values():
        ls.sort(key=lambda c: -c["ev"])
        if len(ls) < 2:
            continue
        pair = ls[:2]
        try:
            p = _combo_prob(db, pair)
        except ValueError:
            continue
        price = pair[0]["price"] * pair[1]["price"]
        if p * price - 1 >= EXPRESS_EV:
            s = stake_for(p, price, free, st["bank"], cap=ex.express_stake_cap(2))
            if s:
                _place(db, pair, s, "sgp")
                free -= s
                n += 1
    # кросс-матч экспресс: rest — уже одна лучшая нога на матч (независимы)
    by_day: Dict[str, List[dict]] = {}
    for c in rest:
        by_day.setdefault(c["day"], []).append(c)
    for day, cs in by_day.items():
        cs.sort(key=lambda c: -c["ev"])
        legs = cs[:3]
        if len(legs) < 2:
            continue
        p = _combo_prob(db, legs)
        price = 1.0
        for l in legs:
            price *= l["price"]
        if p * price - 1 >= EXPRESS_EV:
            s = stake_for(p, price, free, st["bank"],
                          cap=ex.express_stake_cap(len(legs)))
            if s:
                _place(db, legs, s, "express")
                free -= s
                n += 1
    if sport is None:
        n += premium_decide(db, now)
    return n


# ------------------------------------------------------------------ премиум
def premium_state(db) -> dict:
    """Отдельный счёт премиум-контура (ноги от 80%, сумма — ¼ Келли)."""
    cs = db.execute("SELECT * FROM coupons WHERE source='bank' "
                    "AND note IN ('premium','premium_sgp')").fetchall()
    settled = [c for c in cs if c["result"] is not None]
    pending = [c for c in cs if c["result"] is None]
    bank = PREMIUM_START + sum((c["payout"] or 0) - c["stake"] for c in settled)
    return {"bank": bank, "free": bank - sum(c["stake"] for c in pending),
            "settled": settled, "pending": pending}


def _premium_bet_exists(db, home: str, away: str, day: str) -> bool:
    return db.execute(
        "SELECT 1 FROM picks p JOIN coupons c ON c.id = p.coupon_id "
        "WHERE c.note IN ('premium','premium_sgp') AND p.home=? AND p.away=? "
        "AND substr(p.kickoff,1,10)=?",
        (home, away, day)).fetchone() is not None


def premium_decide(db, now: Optional[datetime] = None) -> int:
    """Премиум: самое проходимое — ноги padj ≥ 80% и кэф ≥ PREMIUM_MIN_ODDS
    по цене не ниже честной.
    Окно сверки T-60…T-10 минут до старта (вратари, травмы, движение цены).
    Двойник из двух лучших ног разных матчей (если комбо не в минус),
    иначе одинар лучшей ноги."""
    from .value import min_price
    now = now or _now()
    st = premium_state(db)
    if st["bank"] < MIN_STAKE:
        return 0
    lo = (now + timedelta(minutes=PREMIUM_T[0])).isoformat()
    hi = (now + timedelta(minutes=PREMIUM_T[1])).isoformat()
    # строго цена Пари/Фонбет (src='ru'): src='best' завышает EV и занижает
    # implied для overconfidence; best — только справка в дашборде
    rows = [dict(r) for r in db.execute(
        "SELECT * FROM vbank_cands WHERE kickoff BETWEEN ? AND ? "
        "AND price IS NOT NULL AND price >= ? AND src='ru'",
        (lo, hi, PREMIUM_MIN_ODDS)).fetchall()]
    # периодные рынки — не для премиума до калибровки модели (19.12)
    rows = [r for r in rows if not _cand_period(r)]
    # OT-коррекция до гейта p ≥ PREMIUM_MIN_P (иначе сниженная нога проскочит)
    _apply_ot(db, rows, now)
    _apply_fact(db, rows, now)
    rows = [c for c in rows if not c.get("fact_blocked")
            and (c["padj"] or 0.0) >= PREMIUM_MIN_P]
    rows = [c for c in rows
            if check_price_corridor(*_cand_key(c)[:2], c["price"], db)]
    # гейт reliability: бакеты, где модель завышает p (Δ≤−3 п.п., n≥30) и CLV
    # real_bets не подтверждён — ноги не для банка (только отображение в UI)
    from . import model_audit as ma
    rules = ma.rules(db)
    rows = [c for c in rows if not ma.gate_for(rules, c["padj"])]
    best: Dict[tuple, dict] = {}
    for c in rows:
        if c["price"] < min_price(c["padj"]):     # без минуса против честной цены
            continue
        if (c.get("sport") or "football") == "hockey" and not goalies_ok(c):
            continue
        if _premium_bet_exists(db, c["home"], c["away"], c["day"]):
            continue
        k = (c["day"], c["home"], c["away"])
        if k not in best or c["padj"] > best[k]["padj"]:
            best[k] = c
    legs = sorted(best.values(), key=lambda c: -c["padj"])[:2]
    n = 0
    if legs:
        if len(legs) == 2:
            try:
                p = _combo_prob(db, legs)   # разные матчи — произведение; same-game — только joint
            except ValueError:
                p = 0.0                     # НБА/same-game без joint — комбо запрещено, будет одинар
            price = round(legs[0]["price"] * legs[1]["price"], 3)
            if p * price - 1 >= 0:
                from . import express as ex
                # p де-байасирован выше по стеку (vbank.stake_for) — не дублируем
                s = stake_for(p, price, st["free"], st["bank"], cap=ex.express_stake_cap(2))
                if s:
                    _place(db, legs, s, "premium")
                    n += 1
        if not n:
            s = stake_for(legs[0]["padj"], legs[0]["price"], st["free"], st["bank"])
            if s:
                _place(db, [legs[0]], s, "premium")
                n += 1
    # отдельная группа: same-game двойник с joint (матчи, не занятые премиумом выше)
    n += _premium_sgp(db, rows)
    return n


def _premium_sgp(db, rows: List[dict]) -> int:
    """Отдельная группа премиума — same-game комбо с joint из матрицы счёта.
    Ноги ≥ 80% и кэф ≥ PREMIUM_MIN_ODDS по цене не ниже честной, вратари
    подтверждены; НБА и пары без joint запрещены (_combo_prob).
    Ранжирование — по joint: самое проходимое.
    Одна ставка на матч: матчи, где уже есть премиум-ставка, пропускаются."""
    from . import express as ex
    from .value import min_price
    st = premium_state(db)
    if st["free"] < MIN_STAKE:
        return 0
    by_match: Dict[tuple, Dict[str, dict]] = {}
    for c in rows:
        if c.get("src") != "ru":      # премиум — только по цене Пари/Фонбет
            continue
        if _cand_period(c):           # периодные — не для премиума (19.12)
            continue
        if c["price"] < PREMIUM_MIN_ODDS:
            continue
        if c["price"] < min_price(c["padj"]):
            continue
        if (c.get("sport") or "football") == "hockey" and not goalies_ok(c):
            continue
        if _premium_bet_exists(db, c["home"], c["away"], c["day"]):
            continue
        m = by_match.setdefault((c["day"], c["home"], c["away"]), {})
        if c["bet"] not in m or c["price"] > m[c["bet"]]["price"]:
            m[c["bet"]] = c
    pairs = []
    for ls in by_match.values():
        legs = sorted(ls.values(), key=lambda c: -c["padj"])[:2]
        if len(legs) < 2:
            continue
        try:
            p = _combo_prob(db, legs)
        except ValueError:
            continue
        price = round(legs[0]["price"] * legs[1]["price"], 3)
        if p * price - 1 >= 0:
            pairs.append((p, price, legs))
    if not pairs:
        return 0
    p, price, legs = max(pairs, key=lambda x: x[0])   # самое проходимое комбо
    s = stake_for(p, price, st["free"], st["bank"], cap=ex.express_stake_cap(2))
    if not s:
        return 0
    _place(db, legs, s, "premium_sgp")
    return 1


# ------------------------------------------------------------------ отчёт
def due(now: datetime) -> bool:
    return now.weekday() in REPORT_DAYS


def render(db, now: Optional[datetime] = None) -> str:
    from .ru_names import ru
    now = now or _now()
    st = state(db)
    last = db.execute("SELECT bank, ts FROM vbank_reports ORDER BY ts DESC LIMIT 1").fetchone()
    settled = st["settled"]
    won = [c for c in settled if (c["result"] or 0) >= 1]
    staked = sum(c["stake"] for c in settled)
    ret = sum(c["payout"] or 0 for c in settled)
    out = ["🏦 <b>Виртуальный банк footy</b> (без денег)",
           f"Банк: <b>{st['bank']:.0f}₽</b> из цели {TARGET:.0f}₽ (старт {START:.0f}₽)"
           + (f" · с прошлого отчёта {st['bank'] - last['bank']:+.0f}₽" if last else ""),
           f"В игре: {len(st['pending'])} ставок на {st['locked']:.0f}₽"]
    if settled:
        out.append(f"Рассчитано {len(settled)}: зашло {len(won)}, поставлено {staked:.0f}₽, "
                   f"вернулось {ret:.0f}₽, ROI {(ret - staked) / staked * 100:+.1f}%")
        for kind, name in (("single", "одинары"), ("express", "экспрессы"),
                           ("sgp", "same-game (joint)")):
            ks = [c for c in settled if c["note"] == kind]
            if ks:
                s = sum(c["stake"] for c in ks)
                r = sum(c["payout"] or 0 for c in ks)
                out.append(f"  {name}: {sum(1 for c in ks if (c['result'] or 0) >= 1)} из {len(ks)}, "
                           f"{r - s:+.0f}₽")
    else:
        out.append("Рассчитанных ставок пока нет.")
    # последние ставки
    recent = db.execute(
        "SELECT c.id, c.stake, c.price, c.result, c.note, group_concat(p.home || ' — ' || p.away "
        "|| ': ' || p.bet, ' + ') AS legs FROM coupons c JOIN picks p ON p.coupon_id=c.id "
        "WHERE c.source='bank' GROUP BY c.id ORDER BY c.id DESC LIMIT 8").fetchall()
    if recent:
        out += ["", "Последние ставки:"]
        for c in recent:
            mark = "⏳" if c["result"] is None else "✅" if c["result"] >= 1 else \
                "↩️" if c["result"] > 0 else "❌"
            legs = c["legs"]
            for name in set(x for part in legs.split(" + ") for x in part.split(":")[0].split(" — ")):
                legs = legs.replace(name, ru(name))
            out.append(f"{mark} {c['stake']:.0f}₽ × {c['price']:.2f} — {html.escape(legs)}")
    # чему научился
    seg = learn(db)
    from .picks import GROUP_RU
    notes = sorted(((k, s) for k, s in seg.items() if s["n"] >= 8 and abs(s["k"] - 1) >= 0.05),
                   key=lambda x: abs(x[1]["k"] - 1), reverse=True)[:6]
    out += ["", "Чему научился (заход против обещанного → поправка шанса):"]
    if notes:
        for (g, b), s in notes:
            out.append(f"  {GROUP_RU.get(g, g)}, шанс {b}%: зашло {s['won']:.0f} из {s['n']}, "
                       f"ждал {s['exp']:.1f} → шансы ×{s['k']:.2f}")
    else:
        out.append("  пока мало рассчитанных ставок для выводов (нужно 8+ в сегменте)")
    out.append(f"<i>Правила: «Песок» — EV ≥ +{MIN_EV * 100:.0f}%, edge ≥ "
               f"{SAND_EDGE * 100:.0f} п.п., шанс ≥ {SAND_P * 100:.0f}%, потолка кэфа нет; "
               f"экспресс 2–3 ноги от +{EXPRESS_EV * 100:.0f}%, сумма — ¼ Келли: "
               f"одинар ≤ {SINGLE_MAX_SHARE * 100:.1f}%, двойник ≤ 0.5%, тройник ≤ 0.3% банка.</i>")
    return "\n".join(out)


def mark_reported(db, now: Optional[datetime] = None) -> None:
    db.execute("INSERT INTO vbank_reports VALUES (?, ?)",
               ((now or _now()).isoformat(timespec="seconds"), state(db)["bank"]))
    db.commit()


PAPER_START, PAPER_TARGET = 10000.0, 100000.0
PAPER_STOP_LOSSES = 2      # дневной стоп как в value-контуре


def paper_sim(db, start: float = PAPER_START, target: float = PAPER_TARGET) -> dict:
    """Paper-банк как СИМУЛЯЦИЯ на песочных исходах (picks source='sandbox'):
    стейки stake.recommend (¼ Kelly, де-байас из всех исходов), дневной стоп
    после 2 лузов подряд и экспозиция exposure.effective с лимитом как в
    реальном контуре. Рост — гипотеза при допущении что модель права;
    edge подтвердит только CLV реальных ставок. simulated=True всегда."""
    from . import exposure, stake
    try:
        rows = db.execute(
            "SELECT kickoff, settled_at, sport, grp, bet, prob, price, result "
            "FROM picks WHERE source='sandbox' AND result IN (0,1) "
            "AND prob IS NOT NULL AND price IS NOT NULL "
            "ORDER BY COALESCE(settled_at, kickoff), id").fetchall()
    except sqlite3.OperationalError:
        rows = []
    limit = exposure._limit(db)
    bank, peak, max_dd = start, start, 0.0
    curve = [{"t": None, "bank": bank}]
    day, day_losses, day_bets = None, 0, []
    wins = bets_n = 0
    for r in rows:
        d = (r["settled_at"] or r["kickoff"] or "")[:10]
        if d != day:
            day, day_losses, day_bets = d, 0, []
        if day_losses >= PAPER_STOP_LOSSES:
            continue                       # дневной стоп: остаток дня пропускаем
        rec = stake.recommend(r["prob"], r["price"], bank=bank, mode="kelly",
                              db=None)     # без реальных лимитов БД — свои ниже
        pct = rec["pct"]
        if pct <= 0:
            continue
        head = max(0.0, limit - exposure.effective(day_bets))
        pct = min(pct, head)               # экспозиция с корреляцией как в реальном
        if pct <= 0:
            continue
        day_bets.append({"stake_pct": pct, "sport": r["sport"],
                         "market": r["grp"], "side": r["bet"]})
        bets_n += 1
        if r["result"] == 1:
            wins += 1
            bank += pct * bank * (r["price"] - 1)
            day_losses = 0
        else:
            bank -= pct * bank
            day_losses += 1
        peak = max(peak, bank)
        max_dd = max(max_dd, (peak - bank) / peak if peak else 0.0)
        curve.append({"t": r["settled_at"] or r["kickoff"], "bank": round(bank, 2)})
    try:
        clv_n = db.execute("SELECT COUNT(*) c FROM real_bets "
                           "WHERE clv IS NOT NULL").fetchone()["c"]
    except sqlite3.OperationalError:
        clv_n = 0
    return {"simulated": True, "start": start, "target": target,
            "bank": round(bank, 2), "bets": bets_n, "wins": wins,
            "hit": wins / bets_n if bets_n else None,
            "max_drawdown_pct": max_dd * 100,
            "progress": min(1.0, max(0.0, (bank - start) / (target - start))),
            "curve": curve, "real_clv_n": clv_n,
            "disclaimer": "рост = гипотеза при допущении что модель права; "
                          f"edge подтвердит только CLV реальных ставок "
                          f"(сейчас n={clv_n}). Не доказанный ROI."}
