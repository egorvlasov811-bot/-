"""Архив прогнозов и ставок с автоматической проверкой по итогам матчей.

Две стороны в одном архиве:
  * source='footy' — что советовал бот/я: ставка, шанс (и диапазон), порог
    «брать от», кэф и контора на момент совета, статус VALUE/LEAN;
  * source='user'  — реальные ставки пользователя (одинары и экспрессы) с
    суммой, кэфом и, если известен, итогом (в т.ч. продажа купона).

`grade` раз в день (утренняя рассылка) находит счёт, жёлтые, угловые
(data/results.py) и рассчитывает каждую ногу; `report` — заход против
заявленного шанса, ROI по кэфам, Brier, разрез по рынкам; у пользователя —
поставлено/возвращено, по числу ног в купоне.

Карточки считаются по правилам российских контор — только жёлтые
(красные отдельно, в статистике калибровки).
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

DEFAULT_DB = os.environ.get("FOOTY_DB", "footy.db")
GRADE_AFTER_H = 2.5          # матч точно закончился

SCHEMA = """
CREATE TABLE IF NOT EXISTS picks (
  id INTEGER PRIMARY KEY, created_at TEXT, source TEXT, coupon_id INTEGER,
  sport TEXT, competition TEXT, kickoff TEXT, home TEXT, away TEXT, bet TEXT,
  grp TEXT, prob REAL, lo REAL, hi REAL, need REAL, price REAL, book TEXT,
  status TEXT, stake REAL, result REAL, settled_at TEXT, note TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS picks_footy_uniq
  ON picks(source, home, away, bet, substr(kickoff, 1, 10)) WHERE source = 'footy';
CREATE TABLE IF NOT EXISTS coupons (
  id INTEGER PRIMARY KEY, created_at TEXT, source TEXT, stake REAL, price REAL,
  result REAL, payout REAL, cashout REAL, settled_at TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS match_stats (
  sport TEXT, home TEXT, away TEXT, day TEXT, hg INTEGER, ag INTEGER,
  yc INTEGER, rc INTEGER, corners INTEGER, cards_mean REAL,
  PRIMARY KEY (sport, home, away, day)
);
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
"""


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    db = sqlite3.connect(path or DEFAULT_DB, timeout=30)   # бот и таймеры пишут параллельно
    db.row_factory = sqlite3.Row
    from .journal import _wal
    _wal(db)
    db.executescript(SCHEMA)
    if "close_price" not in {r[1] for r in db.execute("PRAGMA table_info(picks)")}:
        try:   # кэф Пари перед стартом (проверка за 40–75 мин) — для CLV
            db.execute("ALTER TABLE picks ADD COLUMN close_price REAL")
            db.commit()
        except sqlite3.OperationalError:
            pass
    backfill_nba_close(db)   # миграция: close/settled_at для старых NBA-picks
    return db


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def group_of(bet: str) -> str:
    """Рынок ставки для разреза: outcome/goals/btts/team/handicap/cards/corners."""
    t = bet.lower()
    if re.search(r"\s+и\s+|\s\+\s|&|;", t):     # «+2» у форы — не комбо
        return "combo"
    if re.search(r"ж/к|карт|желт", t):
        return "cards"
    if "углов" in t:
        return "corners"
    if "обе" in t:
        return "btts"
    if re.search(r"\bит|инд", t):
        return "team"
    if re.search(r"фора|^ф[12]?\b|ф[12]\s*\(", t):
        return "handicap"
    if re.search(r"т[бм]|тотал|больше|меньше", t):
        return "goals"
    return "outcome"


# ------------------------------------------------------------------ запись
def add_pick(db, *, source: str, home: str, away: str, kickoff: str, bet: str,
             sport: str = "football", competition: str = "", prob: Optional[float] = None,
             lo: Optional[float] = None, hi: Optional[float] = None,
             need: Optional[float] = None, price: Optional[float] = None,
             book: str = "", status: str = "", stake: Optional[float] = None,
             coupon_id: Optional[int] = None, note: str = "") -> Optional[int]:
    """Новая запись; совет footy по тому же матчу и ставке за день — не дублируем
    (остаётся ПЕРВЫЙ совет: так честнее для CLV)."""
    cur = db.execute(
        "INSERT OR IGNORE INTO picks (created_at, source, coupon_id, sport, competition, "
        "kickoff, home, away, bet, grp, prob, lo, hi, need, price, book, status, stake, note) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (_now(), source, coupon_id, sport, competition, kickoff, home, away, bet,
         group_of(bet), prob, lo, hi, need, price, book, status, stake, note))
    pid = cur.lastrowid if cur.rowcount else None
    if pid and source in ("footy", "value", "bank", "paper"):
        try:
            from . import advice_journal
            advice_journal.log_tip(db, pid)
        except Exception as e:
            print(f"advice_journal: {e}")
    return pid


def record_card(db, d: dict, picks: Sequence[dict]) -> int:
    """Советы карточки матча (cards.card_picks) -> архив footy."""
    mean = (((d.get("props") or {}).get("cards") or {}).get("mean"))
    if mean:      # для калибровки карточек: сколько ждал Pinnacle
        day = (d.get("kickoff") or "")[:10]
        db.execute("INSERT OR IGNORE INTO match_stats (sport, home, away, day) VALUES "
                   "('football', ?, ?, ?)", (d["home"], d["away"], day))
        db.execute("UPDATE match_stats SET cards_mean=? WHERE sport='football' AND home=? "
                   "AND away=? AND day=?", (mean, d["home"], d["away"], day))
        db.commit()
    n = 0
    for p in picks:
        if add_pick(db, source="footy", home=d["home"], away=d["away"],
                    kickoff=d.get("kickoff", ""), competition=d.get("competition", ""),
                    bet=p["bet"], prob=p["prob"], lo=p.get("lo"), hi=p.get("hi"),
                    need=p.get("need"), price=p.get("price"), book=p.get("book", ""),
                    status=p["status"]):
            n += 1
    return n


# ------------------------------------------------------------------ ставки пользователя
NUM = r"(\d+(?:[.,]\d+)?)"


@dataclass
class UserCoupon:
    legs: List[Tuple[str, str, str, Optional[float], str]] = field(default_factory=list)
    stake: Optional[float] = None       # (home, away, bet, price, sport)
    price: Optional[float] = None
    day: Optional[str] = None
    outcome: Optional[str] = None       # win / loss / cashout
    cashout: Optional[float] = None
    errors: List[str] = field(default_factory=list)


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def parse_user(text: str, today: Optional[date] = None) -> UserCoupon:
    """Купон текстом, как в калькуляторе, плюс служебные строки:

        21.10
        Бавария - Арсенал: Арсенал не проиграет и ТМ 3.5 2.60
        Брюгге - Ланс: ж/к ТБ 3.5 1.70
        итого 4.42
        сумма 400
        проиграл | выиграл | продал 310
    """
    from .coupon import CouponError, split_match, split_price
    today = today or datetime.now(timezone.utc).date()
    c = UserCoupon()
    for raw in (text or "").splitlines():
        line = raw.strip()
        low = line.lower().replace("ё", "е")
        if not line:
            continue
        m = re.match(r"^(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?$", low)
        if m:
            y = int(m.group(3)) if m.group(3) else today.year
            y = y + 2000 if y < 100 else y
            c.day = date(y, int(m.group(2)), int(m.group(1))).isoformat()
            continue
        m = re.match(r"^(?:сумма|ставка|поставил)\s*[:=]?\s*" + NUM, low)
        if m:
            c.stake = _f(m.group(1))
            continue
        m = re.match(r"^(?:итого|общий кэф|кэф экспресса|кэф|экспресс)\s*[:=]?\s*" + NUM + r"$", low)
        if m:
            c.price = _f(m.group(1))
            continue
        m = re.match(r"^(?:продал|продан\w*|кэшаут|cashout)\s*(?:за)?\s*" + NUM, low)
        if m:
            c.outcome, c.cashout = "cashout", _f(m.group(1))
            continue
        if re.match(r"^(выиграл|зашел|зашла|зашло|сыграл\w*|win)\b", low):
            c.outcome = "win"
            continue
        if re.match(r"^(проиграл|не зашел|не зашла|не зашло|минус|loss)\b", low):
            c.outcome = "loss"
            continue
        sport = "football"
        if re.match(r"^(🏒|нхл|nhl)\s*:?\s*", low):
            sport, line = "hockey", re.sub(r"^(🏒|нхл|nhl)\s*:?\s*", "", line, flags=re.I)
        elif re.match(r"^(🏀|нба|nba)\s*:?\s*", low):
            sport, line = "basketball", re.sub(r"^(🏀|нба|nba)\s*:?\s*", "", line, flags=re.I)
        try:
            h, a, bet = split_match(line)
            bet, price = split_price(bet)
            c.legs.append((h, a, bet, price, sport))
        except CouponError as e:
            c.errors.append(f"{line[:50]} — {e}")
    if c.price is None and c.legs and all(l[3] for l in c.legs):
        x = 1.0
        for l in c.legs:
            x *= l[3]
        c.price = round(x, 2)
    if c.price is None and len(c.legs) == 1:
        c.price = c.legs[0][3]
    return c


def record_user(db, text: str, today: Optional[date] = None) -> Tuple[Optional[int], UserCoupon]:
    c = parse_user(text, today)
    if not c.legs:
        return None, c
    day = c.day or (today or datetime.now(timezone.utc).date()).isoformat()
    cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, cashout, note) "
                     "VALUES (?,?,?,?,?,?)",
                     (_now(), "user", c.stake, c.price, c.cashout, c.outcome or ""))
    cid = cur.lastrowid
    for h, a, bet, price, sport in c.legs:
        add_pick(db, source="user", home=h, away=a, kickoff=day, bet=bet, sport=sport,
                 price=price, coupon_id=cid,
                 stake=c.stake if len(c.legs) == 1 else None)
    if c.outcome in ("win", "loss", "cashout"):
        _settle_coupon_manual(db, cid, c)
    db.commit()
    return cid, c


def _settle_coupon_manual(db, cid: int, c: UserCoupon) -> None:
    res = {"win": 1.0, "loss": 0.0}.get(c.outcome or "")
    payout = None
    if c.stake:
        if c.outcome == "cashout":
            payout = c.cashout
        elif res is not None and c.price:
            payout = c.stake * c.price * res
    db.execute("UPDATE coupons SET result=?, payout=?, settled_at=? WHERE id=?",
               (res, payout, _now(), cid))


# ------------------------------------------------------------------ расчёт
def _line_outcome(x: float, line: float, over: bool) -> float:
    if x == line:
        return 0.5
    return 1.0 if (x > line) == over else 0.0


def settle_football(bet: str, home: str, away: str, st: dict) -> Optional[float]:
    """1 / 0 / 0.5 (возврат на целой линии) / None — не умеем."""
    from .coupon import CouponError, parse_bet
    try:
        legs = parse_bet(bet, {"home": home, "away": away})
    except CouponError:
        return None
    res = 1.0
    for leg in legs:
        if leg.score is not None:
            x = leg.score(st["hg"], st["ag"])
        elif leg.prop is not None:
            kind, ln, over = leg.prop
            v = st.get("yc") if kind == "cards" else st.get("corners")
            if v is None:
                return None
            x = _line_outcome(v, ln, over)
        else:
            return None
        if x == 0:
            return 0.0
        res = min(res, x)
    return res


REG_MARK = "(осн. время)"


def settle_us(bet: str, home: str, away: str, hg: int, ag: int,
              reg: Optional[Tuple[int, int]] = None,
              periods: Optional[tuple] = None,
              team_periods: Optional[tuple] = None) -> Optional[float]:
    """НХЛ/НБА: «Победа X (с ОТ)», «Фора X +1.5», «ТБ 5.5», П1/П2,
    «X не проиграет», комбо через «и» («Детройт не проиграет и ТБ 5.5»).
    Пометка «(осн. время)» — по счёту 60 минут reg (без него — не рассчитать).
    «(N-й период)» — по голам в периоде: periods=(p1,p2,p3) и/или
    team_periods=(hp1,ap1,hp2,ap2,hp3,ap3); без данных — None (не рассчитать).
    Половины/четверти NBA не хранятся — тоже None."""
    from .coupon import team_score
    t = bet.strip()
    pm = re.search(r"\((\d)-й период\)\s*$", t)
    if pm:
        p = int(pm.group(1))
        base = t[:pm.start()].strip()
        if team_periods and len(team_periods) >= 2 * p \
                and team_periods[(p - 1) * 2] is not None:
            return settle_us(base, home, away,
                             team_periods[(p - 1) * 2], team_periods[(p - 1) * 2 + 1])
        if periods and len(periods) >= p and periods[p - 1] is not None:
            m = re.match(r"^(ТБ|ТМ)\s*\(?\s*" + NUM, base, re.I)
            if m:
                return _line_outcome(periods[p - 1], _f(m.group(2)),
                                     m.group(1).upper() == "ТБ")
        return None
    if re.search(r"\(\d-я (?:половина|четверть)\)\s*$", t):
        return None                     # периодных счетов NBA в базе нет
    if REG_MARK in t:
        if reg is None:
            return None
        t = t.replace(REG_MARK, "").strip()
        hg, ag = reg
        if t.lower() == "ничья":
            return 1.0 if hg == ag else 0.0
        if t.lower() in ("не будет ничьей", "12"):
            return 1.0 if hg != ag else 0.0
        if t.upper() in ("1X", "1Х"):          # двойной шанс, как пишет Пари
            return 1.0 if hg >= ag else 0.0
        if t.upper() in ("X2", "Х2"):
            return 1.0 if hg <= ag else 0.0
        t = re.sub(r"^(фора\s+.+?\s+)0$", r"\1+0", t, flags=re.I)   # «Фора X 0» = «+0»
        m = re.match(r"^(.+?)\s+не проиграет$", t, re.I)
        if m:
            sh, sa = team_score(m.group(1), home), team_score(m.group(1), away)
            if max(sh, sa) < 0.6:
                return None
            d = hg - ag if sh >= sa else ag - hg
            return 1.0 if d >= 0 else 0.0
        m = re.match(r"^победа\s+(.+)$", t, re.I)
        if m:
            sh, sa = team_score(m.group(1), home), team_score(m.group(1), away)
            if max(sh, sa) < 0.6:
                return None
            d = hg - ag if sh >= sa else ag - hg
            return 1.0 if d > 0 else 0.0
    parts = re.split(r"\s+и\s+|\s+\+\s+", t)
    if len(parts) > 1:
        rs = [settle_us(x, home, away, hg, ag) for x in parts]
        if 0.0 in rs:
            return 0.0
        return None if None in rs else min(rs)
    m = re.match(r"^(ТБ|ТМ)\s*\(?\s*" + NUM, t, re.I)
    if m:
        return _line_outcome(hg + ag, _f(m.group(2)), m.group(1).upper() == "ТБ")

    def side(name: str) -> Optional[str]:
        sh, sa = team_score(name, home), team_score(name, away)
        if max(sh, sa) < 0.6:
            return None
        return "home" if sh >= sa else "away"
    m = re.match(r"^(.+?)\s+ит([бм])\s*\(?\s*" + NUM + r"\)?$", t, re.I) or \
        re.match(r"^ит([бм])\s+(.+?)\s+" + NUM + r"$", t, re.I)
    if m:
        team, bm, ln = (m.group(1), m.group(2), m.group(3)) if not t.lower().startswith("ит") \
            else (m.group(2), m.group(1), m.group(3))
        s = side(team)
        if s is None:
            return None
        return _line_outcome(hg if s == "home" else ag, _f(ln), bm.lower() == "б")
    m = re.match(r"^фора\s+(.+?)\s*([+-]\s*" + NUM + r")$", t, re.I)
    if m:
        s = side(m.group(1))
        if s is None:
            return None
        h = _f(m.group(2).replace(" ", ""))
        diff = hg - ag if s == "home" else ag - hg
        return _line_outcome(diff, -h, True)
    m = re.match(r"^(.+?)\s+не проиграет$", t, re.I)
    if m:   # двойной шанс в основное время: по итоговому счёту ясно не всегда
        s = side(m.group(1))
        if s is None:
            return None
        diff = hg - ag if s == "home" else ag - hg
        return 1.0 if diff > 0 else 0.0 if diff < -1 else None   # −1 мог быть ОТ
    m = re.match(r"^(?:победа|п)\s*(.+?)(?:\s*\(с ОТ\))?$", t, re.I)
    if m:
        s = {"1": "home", "2": "away"}.get(m.group(1).strip()) or side(m.group(1))
        if s is None:
            return None
        return 1.0 if (hg > ag) == (s == "home") else 0.0
    return None


_YOUTH = re.compile(r"\bU-?\d{2}\b|women|femin|\bW\b|youth|reserve|\bII\b|\bB\b|\(ж\)", re.I)


def _youth(name: str) -> bool:
    """Молодёжные, женские и вторые составы — в тот же день у тех же клубов."""
    return bool(_YOUTH.search(name or ""))


def _find_football(res, home: str, away: str, kickoff: str, exact: bool):
    from .coupon import team_score
    from .data.results import FINISHED, candidate_days
    best, best_s = None, 0.0
    for day in candidate_days(kickoff, 0 if exact else 1):
        for f in res.football_any(day):
            if _youth(f["home"]) or _youth(f["away"]):
                continue
            sh, sa = team_score(home, f["home"]), team_score(away, f["away"])
            s = (sh + sa) / 2 if min(sh, sa) >= 0.6 and max(sh, sa) >= 0.8 else 0.0
            if s > best_s:
                best, best_s = f, s
        if best is not None:
            break
    if best is None or best["status"] not in FINISHED:
        return None
    return best


def _reg_score(g: dict) -> Optional[Tuple[int, int]]:
    """Счёт 60 минут: в ОТ/буллитах у победителя минус решающий «гол»."""
    if "ot" not in g:
        return None
    hg, ag = g["hg"], g["ag"]
    if g["ot"]:
        return (hg - 1, ag) if hg > ag else (hg, ag - 1)
    return hg, ag


def _find_us(res, sport: str, home: str, away: str, kickoff: str):
    from .coupon import team_score
    from .data.results import candidate_days
    best, best_s = None, 0.0
    for day in candidate_days(kickoff, 1):
        for g in res.us_day(sport, day):
            sh, sa = team_score(home, g["home"]), team_score(away, g["away"])
            s = (sh + sa) / 2 if min(sh, sa) >= 0.6 else 0.0
            if s > best_s and g["final"]:
                best, best_s = g, s
    return best


def _save_stats(db, sport, home, away, day, st) -> None:
    """Счёт и статистика матча; уже известные жёлтые/угловые не затираем."""
    db.execute("INSERT OR IGNORE INTO match_stats (sport, home, away, day) VALUES (?,?,?,?)",
               (sport, home, away, day))
    db.execute("UPDATE match_stats SET hg=?, ag=?, yc=COALESCE(?, yc), rc=COALESCE(?, rc), "
               "corners=COALESCE(?, corners) WHERE sport=? AND home=? AND away=? AND day=?",
               (st.get("hg"), st.get("ag"), st.get("yc"), st.get("rc"), st.get("corners"),
                sport, home, away, day))


class _Memo:
    """Итоги дня — один запрос за прогон: незавершённый день (ESPN) не кэшируется
    на диск, и без этого каждая нога заново опрашивала 21 лигу."""

    def __init__(self, res):
        self.res, self._m = res, {}

    def football_any(self, day):
        k = ("fb", day)
        if k not in self._m:
            self._m[k] = self.res.football_any(day)
        return self._m[k]

    def us_day(self, sport, day):
        k = (sport, day)
        if k not in self._m:
            self._m[k] = self.res.us_day(sport, day)
        return self._m[k]

    def football_stats(self, fid):
        return self.res.football_stats(fid)


def _nhl_periods(db, home: str, away: str, kickoff: str):
    """(periods, team_periods) из nhl_results для периодных ставок: матч ищем
    в nhl_snapshots по названиям и дате старта. None — данных нет."""
    from . import teams
    try:
        snaps = db.execute("SELECT game_id, home, away, start FROM nhl_snapshots").fetchall()
        cands = {(s["home"], s["away"]): s["game_id"] for s in snaps
                 if (s["start"] or "")[:10] == (kickoff or "")[:10]}
        gid = teams.match_pair(home, away, cands)
        if gid is None:
            return None, None
        r = db.execute("SELECT p1, p2, p3, hp1, ap1, hp2, ap2, hp3, ap3 "
                       "FROM nhl_results WHERE game_id=?", (gid,)).fetchone()
        if r is None:
            return None, None
        return (r["p1"], r["p2"], r["p3"]), \
               (r["hp1"], r["ap1"], r["hp2"], r["ap2"], r["hp3"], r["ap3"])
    except Exception:
        return None, None


def _team_side(name: str, home: str, away: str) -> Optional[str]:
    n = (name or "").strip().lower()
    if n and home and n in home.lower():
        return "home"
    if n and away and n in away.lower():
        return "away"
    return None


def _us_leg_from_bet(bet: str, home: str, away: str):
    """Русская метка ноги → (market, side, point) для us_odds: тоталы/форы/ml
    полного матча. Рег-рынки/ИТБ/комбо us не покрывает → None."""
    t = (bet or "").strip()
    m = re.match(r"^(ТБ|ТМ)\s*\(?\s*([0-9]+(?:\.[0-9]+)?)", t, re.I)
    if m:
        ln = f"{float(m.group(2)):g}"
        if "." not in ln:
            ln += ".0"
        return "totals", ("over" if m.group(1).upper() == "ТБ" else "under"), ln
    m = re.match(r"^Фора\s+(.+?)\s+([+-][0-9]+(?:\.[0-9]+)?)\s*$", t, re.I)
    if m:
        side = _team_side(m.group(1), home, away)
        return ("spreads", side, m.group(2)) if side else None
    m = re.match(r"^Победа\s+(.+?)\s*(\(с ОТ\))?\s*$", t, re.I)
    if m:
        side = _team_side(m.group(1), home, away)
        return ("ml", side, "") if side else None
    if re.match(r"^П1\b", t):
        return "ml", "home", ""
    if re.match(r"^П2\b", t):
        return "ml", "away", ""
    return None


def resolve_close_us(db, r) -> Optional[float]:
    """Closing-кэф ноги NBA из us_odds (последняя до старта); fallback для ml —
    closing-кэфы nba_results. Sport нормализуется алиасом (basketball→nba),
    stored picks.sport не меняется (backward compat)."""
    from . import us_odds
    leg = _us_leg_from_bet(r["bet"], r["home"], r["away"])
    day = (r["kickoff"] or "")[:10]
    if leg:
        c = us_odds.closing_for_leg(db, r["sport"], r["home"], r["away"], *leg, day)
        if c:
            return c["price"]
    if leg and leg[0] == "ml" and (r["sport"] or "") in ("basketball", "nba"):
        try:
            row = db.execute(
                "SELECT r.close_ml_h, r.close_ml_a FROM nba_results r "
                "JOIN nba_snapshots s ON s.game_id=r.game_id "
                "WHERE s.home=? AND s.away=? AND substr(s.start,1,10)=? "
                "ORDER BY s.id DESC LIMIT 1",
                (r["home"], r["away"], (r["kickoff"] or "")[:10])).fetchone()
        except sqlite3.Error:
            row = None
        if row:
            v = row["close_ml_h"] if leg[1] == "home" else row["close_ml_a"]
            if v:
                return float(v)
    return None


def backfill_nba_close(db) -> int:
    """Миграция (спека 24.12): существующим NBA-picks с результатом проставить
    close_price из us_odds/nba_results и settled_at, если их нет. Идемпотентно."""
    try:
        rows = db.execute("SELECT * FROM picks WHERE sport IN ('basketball','nba') "
                          "AND result IS NOT NULL AND (close_price IS NULL "
                          "OR settled_at IS NULL)").fetchall()
    except sqlite3.Error:
        return 0
    n = 0
    for r in rows:
        cp = r["close_price"]
        if cp is None:
            cp = resolve_close_us(db, r)
        db.execute("UPDATE picks SET close_price=?, settled_at=? WHERE id=?",
                   (cp, r["settled_at"] or _now(), r["id"]))
        n += 1
    db.commit()
    return n


def grade(db, res=None, now: Optional[datetime] = None) -> int:
    """Рассчитывает все ноги, у которых матч уже сыгран; затем купоны."""
    from .data.results import Results
    res = _Memo(res or Results())
    now = now or datetime.now(timezone.utc)
    rows = db.execute("SELECT * FROM picks WHERE result IS NULL").fetchall()
    done = 0
    for r in rows:
        ko = r["kickoff"] or ""
        exact = len(ko) > 10
        try:
            t = datetime.fromisoformat(ko.replace("Z", "+00:00")) if exact else \
                datetime.fromisoformat(ko[:10] + "T23:59:00+00:00")
        except ValueError:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        if now < t + timedelta(hours=GRADE_AFTER_H):
            continue
        if now > t + timedelta(days=10):        # так и не нашли — не мучаем API
            db.execute("UPDATE picks SET result=-1, settled_at=? WHERE id=?", (_now(), r["id"]))
            continue
        x = None
        try:
            if r["sport"] == "football":
                f = _find_football(res, r["home"], r["away"], ko, exact)
                if f is None:
                    continue
                st = {"hg": f["hg"], "ag": f["ag"]}
                if r["grp"] in ("cards", "corners"):
                    s2 = res.football_stats(f["id"])
                    if s2 is None:
                        continue
                    st.update(s2)
                _save_stats(db, "football", r["home"], r["away"], f["utc"][:10], st)
                x = settle_football(r["bet"], r["home"], r["away"], st)
            else:
                g = _find_us(res, r["sport"], r["home"], r["away"], ko)
                if g is None:
                    continue
                reg = _reg_score(g) if r["sport"] == "hockey" else None
                bet = r["bet"]
                if r["sport"] == "hockey" and r["source"] == "user" and reg is not None \
                        and REG_MARK not in bet and "(с ОТ)" not in bet \
                        and not bet.lower().startswith(("победа", "п1", "п2")):
                    # у Пари/Фонбета тоталы, форы и исходы НХЛ — основное время
                    bet = " и ".join(f"{x} {REG_MARK}"
                                     for x in re.split(r"\s+и\s+|\s+\+\s+", bet))
                x = settle_us(bet, r["home"], r["away"], g["hg"], g["ag"], reg,
                              **(_period_kwargs(db, r) if r["sport"] == "hockey"
                                 and re.search(r"\(\d-й период\)", bet) else {}))
        except Exception:
            continue
        db.execute("UPDATE picks SET result=?, settled_at=? WHERE id=?",
                   (-1 if x is None else x, _now(), r["id"]))
        if (r["sport"] or "") in ("basketball", "nba") and r["close_price"] is None:
            cp = resolve_close_us(db, r)   # closing из us_odds/nba_results для CLV
            if cp:
                db.execute("UPDATE picks SET close_price=? WHERE id=?", (cp, r["id"]))
        done += 1
    _grade_coupons(db)
    db.commit()
    try:
        from . import advice_journal
        advice_journal.sync(db)
    except Exception as e:
        print(f"advice_journal: {e}")
    return done


def _period_kwargs(db, r) -> dict:
    periods, team_periods = _nhl_periods(db, r["home"], r["away"], r["kickoff"] or "")
    return {"periods": periods, "team_periods": team_periods}


def _grade_coupons(db) -> None:
    for c in db.execute("SELECT * FROM coupons WHERE result IS NULL AND cashout IS NULL").fetchall():
        legs = db.execute("SELECT result, price FROM picks WHERE coupon_id=?", (c["id"],)).fetchall()
        if not legs:
            continue
        rs = [l["result"] for l in legs]
        if any(x == 0 for x in rs):
            res = 0.0
        elif any(x is None for x in rs) or any(x == -1 for x in rs):
            continue
        else:
            res = 1.0
            price = c["price"]
            for l in legs:            # возврат ноги — её кэф выпадает из экспресса
                if l["result"] == 0.5 and price and l["price"]:
                    price /= l["price"]
            if price != c["price"]:
                db.execute("UPDATE coupons SET price=? WHERE id=?", (price, c["id"]))
        payout = c["stake"] * (c["price"] or 0) * res if c["stake"] else None
        db.execute("UPDATE coupons SET result=?, payout=?, settled_at=? WHERE id=?",
                   (res, payout, _now(), c["id"]))


# ------------------------------------------------------------------ отчёт
GROUP_RU = {"combo": "комбо в одном матче", "outcome": "исходы", "goals": "тоталы", "btts": "обе забьют", "team": "инд. тоталы",
            "handicap": "форы", "cards": "карточки", "corners": "угловые"}


def _stats(rows) -> dict:
    rs = [r for r in rows if r["result"] is not None and r["result"] >= 0]
    n = len(rs)
    if not n:
        return {"n": 0}
    won = sum(1.0 if r["result"] == 1 else 0.5 if r["result"] == 0.5 else 0.0 for r in rs)
    pr = [r for r in rs if r["prob"] is not None]
    exp = sum(r["prob"] for r in pr)
    brier = sum((r["prob"] - (1.0 if r["result"] == 1 else 0.0)) ** 2 for r in pr) / len(pr) if pr else None
    priced = [r for r in rs if r["price"]]
    pnl = [(r["price"] - 1) if r["result"] == 1 else 0.0 if r["result"] == 0.5 else -1.0
           for r in priced]
    return {"n": n, "won": won, "exp": exp if pr else None, "exp_n": len(pr),
            "hit": won / n, "brier": brier,
            "roi": sum(pnl) / len(pnl) if pnl else None, "roi_n": len(pnl),
            "avg_price": sum(r["price"] for r in priced) / len(priced) if priced else None}


def report(db, days: Optional[int] = None, since: Optional[str] = None) -> dict:
    cond, args = "", []
    if since or days:
        since = since or (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
        cond, args = " AND substr(kickoff,1,10) >= ?", [since]
    out: Dict[str, dict] = {"since": since}
    for src in ("footy", "paper", "user"):
        rows = db.execute("SELECT * FROM picks WHERE source=?" + cond, [src, *args]).fetchall()
        # комбо карточки считаем отдельно (COMBO), в «всего» — только одинары
        singles = [r for r in rows if r["status"] != "COMBO"] if src != "user" else \
            [r for r in rows if r["coupon_id"] is None or
             db.execute("SELECT COUNT(*) FROM picks WHERE coupon_id=?", (r["coupon_id"],)).fetchone()[0] == 1]
        by = {}
        for g in GROUP_RU:
            s = _stats([r for r in rows if r["grp"] == g])
            if s["n"]:
                by[g] = s
        st = {"all": _stats(singles), "legs": _stats(rows), "by_group": by,
              "pending": sum(1 for r in rows if r["result"] is None)}
        if src != "user":
            st["by_status"] = {s: _stats([r for r in rows if r["status"] == s])
                               for s in ("VALUE", "PLAY", "LEAN", "COMBO", "TOP", "PRICE")}
            st["by_prob"] = {k: _stats([r for r in singles if r["prob"] is not None and f(r["prob"])])
                             for k, f in (("от 55%", lambda p: p >= 0.55),
                                          ("ниже 55%", lambda p: p < 0.55))}
        out[src] = st
    cs = db.execute("SELECT c.*, (SELECT COUNT(*) FROM picks p WHERE p.coupon_id=c.id) AS legs, "
                    "(SELECT MIN(substr(kickoff,1,10)) FROM picks p WHERE p.coupon_id=c.id) AS day "
                    "FROM coupons c WHERE source='user'").fetchall()
    cs = [c for c in cs if not since or (c["day"] or "") >= since]
    done = [c for c in cs if c["result"] is not None or c["cashout"] is not None]
    staked = sum(c["stake"] or 0 for c in done)
    ret = sum((c["payout"] or 0) for c in done)
    by_legs: Dict[str, dict] = {}
    for c in done:
        k = "1" if c["legs"] == 1 else "2" if c["legs"] == 2 else "3+"
        b = by_legs.setdefault(k, {"n": 0, "won": 0, "staked": 0.0, "ret": 0.0})
        b["n"] += 1
        b["won"] += 1 if (c["result"] or 0) >= 1 else 0
        b["staked"] += c["stake"] or 0
        b["ret"] += c["payout"] or 0
    out["coupons"] = {"n": len(cs), "settled": len(done), "staked": staked, "returned": ret,
                      "profit": ret - staked, "by_legs": by_legs,
                      "won": sum(1 for c in done if (c["result"] or 0) >= 1),
                      "cashouts": sum(1 for c in done if c["cashout"] is not None)}
    return out


def _line(name: str, s: dict) -> str:
    if not s.get("n"):
        return f"{name}: пока нет рассчитанных"
    t = f"{name}: {s['won']:g} из {s['n']} ({s['hit'] * 100:.0f}%)"
    if s.get("exp") is not None and s["exp_n"] == s["n"]:
        t += f", ожидали {s['exp']:.1f}"
    if s.get("roi") is not None:
        t += f", ROI {s['roi'] * 100:+.1f}% по кэфам"
    if s.get("avg_price"):
        t += f", ср. кэф {s['avg_price']:.2f}"
    return t


def render(rep: dict) -> str:
    out = ["📒 Архив прогнозов" + (f" с {rep['since']}" if rep.get("since") else "")]
    f = rep["footy"]
    out += ["", "Советы footy (одинары):", "  " + _line("всего", f["all"])]
    for s in ("VALUE", "PLAY", "LEAN", "COMBO"):
        if f["by_status"][s].get("n"):
            out.append("  " + _line(s, f["by_status"][s]))
    for k, s in (f.get("by_prob") or {}).items():
        if s.get("n"):
            out.append("  " + _line(f"шанс {k}", s))
    for g, s in f["by_group"].items():
        out.append("  " + _line(GROUP_RU[g], s))
    if f["all"].get("brier") is not None:
        out.append(f"  Brier {f['all']['brier']:.3f} (чем меньше, тем точнее шансы)")
    if f["pending"]:
        out.append(f"  ждут итога: {f['pending']}")
    u, c = rep["user"], rep["coupons"]
    out += ["", "Твои ставки:"]
    if c["settled"]:
        out.append(f"  купонов {c['settled']}: зашло {c['won']}"
                   + (f", продано {c['cashouts']}" if c["cashouts"] else ""))
        out.append(f"  поставлено {c['staked']:.0f}₽, вернулось {c['returned']:.0f}₽, "
                   f"итог {c['profit']:+.0f}₽")
        for k in ("1", "2", "3+"):
            b = c["by_legs"].get(k)
            if b:
                name = {"1": "одинары", "2": "по 2 события", "3+": "экспрессы 3+"}[k]
                out.append(f"  {name}: {b['won']} из {b['n']}, {b['ret'] - b['staked']:+.0f}₽")
    else:
        out.append("  пока нет рассчитанных купонов")
    for g, s in u["by_group"].items():
        out.append("  ноги — " + _line(GROUP_RU[g], s))
    if u["pending"]:
        out.append(f"  ждут итога: {u['pending']} ног")
    out += ["", "На 50+ ставках заход против «ожидали» показывает, честны ли шансы; "
                "ROI на малой выборке — в основном удача."]
    return "\n".join(out)


def ru(name: str) -> str:
    from .ru_names import ru as _ru
    return _ru(name)


def _esc(t: str) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def day_text(db, day: str) -> str:
    """Итоги архива за день (по дате матча) — для утренней рассылки (HTML)."""
    rows = db.execute("SELECT * FROM picks WHERE substr(kickoff,1,10)=? AND result IS NOT NULL "
                      "AND result >= 0 ORDER BY source, kickoff", (day,)).fetchall()
    if not rows:
        return ""
    mark = {1.0: "✅", 0.5: "↩️", 0.0: "❌"}
    out = ["📒 <b>Архив за вчера</b>"]
    for src, title in (("footy", "Мои советы"), ("user", "Твои ставки (ноги)")):
        rs = [r for r in rows if r["source"] == src]
        if not rs:
            continue
        won = sum(1 for r in rs if r["result"] == 1)
        probs = [r["prob"] for r in rs if r["prob"]]
        exp = (f" (ждали ~{sum(probs):.1f} по моим %)"
               if len(probs) == len(rs) else "")
        out.append(f"<b>{title}: {won} из {len(rs)}</b>{exp}")
        for r in rs[:15]:
            tag = f" [{r['status']}]" if r["status"] else ""
            pr = f" · {r['prob'] * 100:.0f}%" if r["prob"] else ""
            out.append(f"{mark.get(r['result'], '•')} " + _esc(
                f"{ru(r['home'])} — {ru(r['away'])}: {r['bet']}"
                + (f" @ {r['price']:g}" if r["price"] else "") + pr + tag))
    out.append("<i>Сводка по рынкам — /mybets</i>")
    return "\n".join(out)


def cards_calibration(db) -> dict:
    """Ждал ли Pinnacle столько карт, сколько было: жёлтые и жёлтые+красные."""
    rows = db.execute("SELECT cards_mean, yc, rc FROM match_stats WHERE cards_mean IS NOT NULL "
                      "AND yc IS NOT NULL").fetchall()
    n = len(rows)
    if not n:
        return {"n": 0}
    m = sum(r["cards_mean"] for r in rows) / n
    y = sum(r["yc"] for r in rows) / n
    yr = sum(r["yc"] + (r["rc"] or 0) for r in rows) / n
    return {"n": n, "expected": m, "yellow": y, "yellow_red": yr, "gap": m - y}


def render_cards(c: dict) -> str:
    if not c.get("n"):
        return "Калибровка карточек: пока нет матчей с линией Pinnacle и статистикой."
    from .props import CARDS_SHIFT
    return (f"Калибровка карточек ({c['n']} матчей): Pinnacle ждал {c['expected']:.2f}, "
            f"жёлтых было {c['yellow']:.2f}, жёлтых+красных {c['yellow_red']:.2f}.\n"
            f"Разрыв с жёлтыми {c['gap']:+.2f}; сейчас поправка FOOTY_CARDS_SHIFT={CARDS_SHIFT:g}. "
            "Менять её — только на 50+ матчах.")


# ------------------------------------------------------------------ дневной лимит
MSK = timezone(timedelta(hours=3))


def get_limit(db) -> Optional[float]:
    r = db.execute("SELECT v FROM settings WHERE k='daily_limit'").fetchone()
    return float(r["v"]) if r and r["v"] else None


def set_limit(db, amount: Optional[float]) -> None:
    db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('daily_limit', ?)",
               ("" if not amount else f"{amount:g}",))
    db.commit()


def day_risk(db, now: Optional[datetime] = None) -> dict:
    """Купоны пользователя, записанные сегодня (МСК): поставлено, вернулось
    (по рассчитанным), в игре; risk — сколько потеряешь, если всё в игре проиграет."""
    now = now or datetime.now(timezone.utc)
    start = datetime.combine(now.astimezone(MSK).date(), datetime.min.time(), MSK)
    since = start.astimezone(timezone.utc).isoformat(timespec="seconds")
    rows = db.execute("SELECT * FROM coupons WHERE source='user' AND created_at >= ?",
                      (since,)).fetchall()
    staked = sum(r["stake"] or 0 for r in rows)
    done = [r for r in rows if r["result"] is not None or r["cashout"] is not None]
    returned = sum(r["payout"] or 0 for r in done)
    pending = sum(r["stake"] or 0 for r in rows if r not in done)
    return {"n": len(rows), "staked": staked, "returned": returned, "pending": pending,
            "risk": staked - returned, "limit": get_limit(db)}


def limit_text(r: dict) -> str:
    """Строка под записанным купоном: сколько осталось до лимита дня."""
    lim = r["limit"]
    base = (f"Сегодня: {r['n']} куп., поставлено {r['staked']:g}₽, вернулось {r['returned']:g}₽"
            + (f", в игре {r['pending']:g}₽" if r["pending"] else ""))
    if not lim:
        return base + "\nЛимит на день не задан: /limit 1000"
    left = lim - r["risk"]
    if left <= 0:
        return (base + f"\n⛔ <b>Лимит дня {lim:g}₽ исчерпан</b> (под риском {r['risk']:g}₽). "
                "Сегодня больше не ставь: отыгрываться — самый дорогой способ проиграть.")
    if left <= lim * 0.25:
        return base + f"\n⚠️ До лимита дня осталось {left:g}₽ из {lim:g}₽ — только одинары, малыми суммами."
    return base + f"\nДо лимита дня {left:g}₽ из {lim:g}₽."


def user_help() -> str:
    return ("Пришли ставку так (одна строка — один матч):\n"
            "/bet\n21.10\nБавария - Арсенал: Арсенал не проиграет и ТМ 3.5 2.60\n"
            "сумма 400\nпроиграл\n\n"
            "Дата и итог — по желанию: без итога бот сам проверит по счёту. "
            "Для экспресса — несколько строк и «итого 5.64». Продажа: «продал 310». "
            "Хоккей/баскетбол: строка начинается с «НХЛ:» / «НБА:».")
