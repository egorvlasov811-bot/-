"""Песочница: виртуальные ставки на наши события по линии Пари (мини-апп бота).

Линия — та же, что бот уже берёт у Пари без входа и без кредитов (data/rubk):
футбол наших лиг (топ-5, еврокубки, Чемпионшип, Нидерланды, Португалия,
Бразилия, Аргентина, MLS, Лига MX, Япония, Китай), НХЛ и НБА. Кэф на момент
ставки сервер берёт сам — цене из приложения не доверяем.

Ставка = купон в общем архиве (coupons/picks, source='sandbox', note=uid) —
рассчитывается тем же picks.grade по итогам матчей; деньги на виртуальный
счёт возвращает settle(). Пускаем только по Telegram ID (sb_access);
счёт 0 — «Claude»: ставит советы бота VALUE/PLAY (autobet) и то, что я
ставлю из чата (`python -m footy sandbox bet`).
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence

from . import picks

START = 10000.0
MIN_STAKE = 10.0
MAX_LEGS = 12
MAX_PRICE = 1000.0
HORIZON_D = 7
CLAUDE = 0
BOOK = os.environ.get("FOOTY_SANDBOX_BOOK", "pari")
AUTOBET_STAKE = 200.0

# футбол «наших» турниров: начало названия турнира у Пари
LEAGUES = [
    ("Лига Чемпионов УЕФА", "ЛЧ"), ("Лига Европы УЕФА", "ЛЕ"), ("Лига конференций УЕФА", "ЛК"),
    ("Англия. Премьер-Лига", "АПЛ"), ("Испания. Примера дивизион", "Ла Лига"),
    ("Германия. Бундеслига. ", "Бундеслига"), ("Италия. Серия А", "Серия А"),
    ("Франция. Лига 1", "Лига 1"), ("Англия. Чемпионшип", "Чемпионшип"),
    ("Нидерланды. Премьер-Лига", "Эредивизи"), ("Португалия. Премьер-Лига", "Португалия"),
    ("Бразилия. Серия А", "Бразилия"), ("Аргентина. Премьер-Лига", "Аргентина"),
    ("США. MLS", "MLS"), ("Мексика. Лига MX", "Лига MX"), ("Япония. Премьер-Лига", "J1"),
    ("Китай. Суперлига", "Китай"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS sb_access (uid INTEGER PRIMARY KEY, name TEXT, added_at TEXT);
CREATE TABLE IF NOT EXISTS sb_accounts (
  uid INTEGER PRIMARY KEY, name TEXT, balance REAL, created TEXT, resets INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sb_bets (
  id INTEGER PRIMARY KEY, uid INTEGER, coupon_id INTEGER, created TEXT, stake REAL,
  price REAL, legs INTEGER, status TEXT, payout REAL, settled_at TEXT, era INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sb_bets_uid ON sb_bets(uid, status);
"""


class BetError(ValueError):
    def __init__(self, msg: str, changed: Optional[dict] = None):
        super().__init__(msg)
        self.changed = changed or {}


def connect(path: Optional[str] = None):
    db = picks.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT OR IGNORE INTO sb_accounts (uid, name, balance, created) VALUES (?,?,?,?)",
               (CLAUDE, "Claude 🤖", START, picks._now()))
    db.commit()
    return db


# ------------------------------------------------------------------ доступ и счёт
def env_ids() -> List[int]:
    raw = os.environ.get("FOOTY_SANDBOX_IDS") or os.environ.get("TELEGRAM_ALLOWED_IDS", "")
    return [int(x) for x in raw.replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()]


def allowed(db, uid: int) -> bool:
    if uid in env_ids():
        return True
    return db.execute("SELECT 1 FROM sb_access WHERE uid=?", (uid,)).fetchone() is not None


def grant(db, uid: int, name: str = "") -> None:
    db.execute("INSERT OR REPLACE INTO sb_access VALUES (?,?,?)", (uid, name, picks._now()))
    db.commit()


def revoke(db, uid: int) -> None:
    db.execute("DELETE FROM sb_access WHERE uid=?", (uid,))
    db.commit()


def account(db, uid: int, name: str = "") -> dict:
    lab = LAB.get(uid) or LAB_NHL.get(uid)
    db.execute("INSERT OR IGNORE INTO sb_accounts (uid, name, balance, created) VALUES (?,?,?,?)",
               (uid, lab[0] if lab else (name or str(uid)), LAB_START if lab else START,
                picks._now()))
    if name and uid != CLAUDE and uid not in LAB and uid not in LAB_NHL:
        db.execute("UPDATE sb_accounts SET name=? WHERE uid=?", (name, uid))
    db.commit()
    return dict(db.execute("SELECT * FROM sb_accounts WHERE uid=?", (uid,)).fetchone())


def reset(db, uid: int) -> dict:
    """Новый старт: 10 000 на счёт; открытые ставки остаются, но в новый счёт не идут."""
    db.execute("UPDATE sb_accounts SET balance=?, resets=resets+1 WHERE uid=?", (START, uid))
    db.execute("UPDATE sb_bets SET era=-1 WHERE uid=? AND era=0", (uid,))
    db.commit()
    return account(db, uid)


# ------------------------------------------------------------------ линия
def _eid(sport: str, home: str, away: str, start: datetime) -> str:
    raw = f"{sport}|{home}|{away}|{start.isoformat()}"
    return sport[0] + hashlib.sha1(raw.encode()).hexdigest()[:11]


def league_short(name: str) -> Optional[str]:
    for prefix, short in LEAGUES:
        if name.startswith(prefix):
            return short
    return None


def _p(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v >= 1.01 else None


def _lines(d: dict, half_only: bool = False) -> List[str]:
    out = sorted(d or {}, key=lambda s: float(s))
    return [ln for ln in out if not half_only or float(ln) % 1 == 0.5]


def spread_rows(sp: dict, key: str, h: str, a: str, tail: str) -> list:
    """Форы парами, как в Пари: Ф1(−1.5) | Ф2(+1.5) в одной строке."""
    home, away = dict(sp.get("home") or {}), dict(sp.get("away") or {})

    def item(side, team, pt, p):
        return (f"{key}.{side}.{pt}", f"{team} ({float(pt):+g})", p, f"Фора {team} {float(pt):+g}{tail}")
    rows = []
    for pt in sorted(home, key=float):
        mirror = next((x for x in away if abs(float(x) + float(pt)) < 1e-9), None)
        if mirror is None:
            continue
        rows += [item("home", h, pt, home.pop(pt)), item("away", a, mirror, away.pop(mirror))]
    rows += [item("home", h, pt, p) for pt, p in sorted(home.items(), key=lambda t: float(t[0]))]
    rows += [item("away", a, pt, p) for pt, p in sorted(away.items(), key=lambda t: float(t[0]))]
    return rows


def markets(ev: dict) -> List[dict]:
    """[{title, outcomes: [{key, label, price, bet}]}] — что можно поставить на событие.
    bet — строка ставки так, как её рассчитывает picks.grade."""
    o, sport, h, a = ev["odds"], ev["sport"], ev["home"], ev["away"]
    out: List[dict] = []

    def add(title, items, cols=None):
        items = [dict(key=k, label=l, price=_p(p), bet=b) for k, l, p, b in items]
        items = [x for x in items if x["price"]]
        if items:
            out.append({"title": title, "outcomes": items, "cols": cols or min(3, len(items))})

    def totals(title, src, key, bet_fmt, half_only=False):
        rows = []
        for ln in _lines(src, half_only):
            v = src[ln]
            rows += [(f"{key}.{ln}.over", f"Больше {ln}", v.get("over"), bet_fmt("Б", ln)),
                     (f"{key}.{ln}.under", f"Меньше {ln}", v.get("under"), bet_fmt("М", ln))]
        add(title, rows, 2)

    if sport == "football":
        x = o.get("1x2") or {}
        add("Исход матча", [("1x2.home", "П1", x.get("home"), "П1"),
                            ("1x2.draw", "X", x.get("draw"), "Ничья"),
                            ("1x2.away", "П2", x.get("away"), "П2")])
        x = o.get("dc") or {}
        add("Двойной шанс", [("dc.1X", "1X", x.get("1X"), "1X"), ("dc.12", "12", x.get("12"), "12"),
                             ("dc.X2", "X2", x.get("X2"), "X2")])
        totals("Тотал голов", o.get("totals") or {}, "totals", lambda bm, ln: f"Т{bm} {ln}")
        x = o.get("btts") or {}
        add("Обе забьют", [("btts.yes", "Да", x.get("yes"), "Обе забьют да"),
                           ("btts.no", "Нет", x.get("no"), "Обе забьют нет")])
        totals(f"Инд. тотал: {h}", o.get("team1") or {}, "team1", lambda bm, ln: f"ИТ{bm}1 {ln}")
        totals(f"Инд. тотал: {a}", o.get("team2") or {}, "team2", lambda bm, ln: f"ИТ{bm}2 {ln}")
        totals("Угловые", o.get("corners") or {}, "corners",
               lambda bm, ln: f"Угловые Т{bm} {ln}", half_only=True)
        totals("Жёлтые карточки", o.get("cards") or {}, "cards",
               lambda bm, ln: f"Ж/К Т{bm} {ln}", half_only=True)
        return out

    R = picks.REG_MARK
    x = o.get("ml") or {}
    ot = " (с ОТ)" if sport == "hockey" else ""
    add("Победа" + (" (с ОТ и буллитами)" if sport == "hockey" else " (с ОТ)"),
        [("ml.home", h, x.get("home"), f"Победа {h}{ot}"),
         ("ml.away", a, x.get("away"), f"Победа {a}{ot}")], 2)
    if sport == "basketball":
        totals("Тотал очков", o.get("totals") or {}, "totals", lambda bm, ln: f"Т{bm} {ln}")
        add("Фора", spread_rows(o.get("spreads") or {}, "spreads", h, a, ""), 2)
        return out
    reg = o.get("reg") or {}
    x = reg.get("1x2") or {}
    add("Исход (осн. время)", [("reg.1x2.home", "П1", x.get("home"), f"Победа {h} {R}"),
                               ("reg.1x2.draw", "X", x.get("draw"), f"Ничья {R}"),
                               ("reg.1x2.away", "П2", x.get("away"), f"Победа {a} {R}")])
    x = reg.get("dc") or {}
    add("Двойной шанс (осн. время)",
        [("reg.dc.1X", "1X", x.get("1X"), f"{h} не проиграет {R}"),
         ("reg.dc.12", "12", x.get("12"), f"Не будет ничьей {R}"),
         ("reg.dc.X2", "X2", x.get("X2"), f"{a} не проиграет {R}")])
    totals("Тотал (осн. время)", reg.get("totals") or {}, "reg.totals",
           lambda bm, ln: f"Т{bm} {ln} {R}")
    add("Фора (осн. время)", spread_rows(reg.get("spreads") or {}, "reg.spreads", h, a, " " + R), 2)
    totals(f"Инд. тотал: {h} (осн. время)", reg.get("team1") or {}, "reg.team1",
           lambda bm, ln: f"{h} ИТ{bm} {ln} {R}")
    totals(f"Инд. тотал: {a} (осн. время)", reg.get("team2") or {}, "reg.team2",
           lambda bm, ln: f"{a} ИТ{bm} {ln} {R}")
    return out


def outcome(ev: dict, key: str) -> Optional[dict]:
    for m in markets(ev):
        for x in m["outcomes"]:
            if x["key"] == key:
                return {**x, "market": m["title"]}
    return None


def main_odds(ev: dict) -> List[Optional[float]]:
    """Три кэфа для строки списка: П1 X П2 (в НХЛ/НБА — победа с ОТ, без ничьей)."""
    o = ev["odds"]
    if ev["sport"] == "football":
        x = o.get("1x2") or {}
        return [_p(x.get("home")), _p(x.get("draw")), _p(x.get("away"))]
    if ev["sport"] == "hockey":
        x = (o.get("reg") or {}).get("1x2") or {}
        if x:
            return [_p(x.get("home")), _p(x.get("draw")), _p(x.get("away"))]
    x = o.get("ml") or {}
    return [_p(x.get("home")), None, _p(x.get("away"))]


class Catalog:
    """События песочницы из линии Пари. Снимки по расписанию (не чаще):
    вечерний в 20:00 МСК раз в день + за час до старта каждой игры."""

    SNAP_TZ = timezone(timedelta(hours=3))     # Europe/Moscow
    EVENING = (20, 0)
    PRE_START = timedelta(minutes=60)          # окно обновления перед стартом
    PRE_WINDOW = timedelta(minutes=10)
    FRESH = timedelta(minutes=5)               # повторно не дёргаем внутри окна

    def __init__(self, rubooks=None, ttl: float = 60, clock=time.time):
        if rubooks is None:
            from .data.rubk import RuBooks
            rubooks = RuBooks(books=BOOK)
        self.rb, self.ttl, self.clock = rubooks, ttl, clock
        self._evs: Dict[str, dict] = {}
        self._snap_at: Optional[datetime] = None
        self._evening_day: Optional[date] = None
        self._lock = threading.Lock()

    def events(self, now: Optional[datetime] = None) -> Dict[str, dict]:
        with self._lock:
            if self._due(now):
                self._evs = self._load()
                taken = now or datetime.now(timezone.utc)
                self._snap_at = taken
                local = taken.astimezone(self.SNAP_TZ)
                if (local.hour, local.minute) >= self.EVENING:
                    self._evening_day = local.date()
            evs = self._evs
        now = now or datetime.now(timezone.utc)
        until = now + timedelta(days=HORIZON_D)
        return {k: e for k, e in evs.items() if now < e["start_dt"] <= until}

    def _due(self, now: Optional[datetime]) -> bool:
        """Снимок нужен, если: каталог пуст · не делали сегодняшний вечерний ·
        ближайшая игра стартует примерно через час, а снимок старше 5 мин."""
        if not self._evs:
            return True
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(self.SNAP_TZ)
        today_20 = local.replace(hour=self.EVENING[0], minute=self.EVENING[1],
                                 second=0, microsecond=0)
        if local >= today_20 and self._evening_day != local.date():
            return True
        if self._snap_at is None or now - self._snap_at > self.FRESH:
            for e in self._evs.values():
                to_start = e["start_dt"] - now
                if self.PRE_START - self.PRE_WINDOW <= to_start \
                        <= self.PRE_START + self.PRE_WINDOW:
                    return True
        return False

    def _load(self) -> Dict[str, dict]:
        out = {}

        def put(sport, league, e):
            ev = {"sport": sport, "league": league, "league_full": e.league, "home": e.home,
                  "away": e.away, "start_dt": e.start, "start": e.start.isoformat(),
                  "odds": e.odds, "book": BOOK}
            ev["id"] = _eid(sport, e.home, e.away, e.start)
            out[ev["id"]] = ev
        for e in self.rb.events(BOOK):
            short = league_short(e.league)
            # «Хозяева - Гости» — служебное событие Пари (спецставки на тур), не матч
            if short and "(ж)" not in e.home and e.home != "Хозяева":
                put("football", short, e)
        for sport, short in (("hockey", "НХЛ"), ("basketball", "НБА")):
            for e in self.rb.us_events(BOOK, sport):
                put(sport, short, e)
        return out

    def event(self, eid: str, full: bool = False) -> Optional[dict]:
        ev = self.events().get(eid)
        if ev is not None and full and ev["sport"] == "hockey" and ev["odds"].get("eid"):
            try:   # инд. тоталы НХЛ — только в росписи матча (один запрос, кэш)
                self.rb._add_team_totals(BOOK, ev["odds"])
            except Exception:
                pass
        return ev


def public(ev: dict, with_markets: bool = False) -> dict:
    d = {k: ev[k] for k in ("id", "sport", "league", "league_full", "home", "away", "start")}
    d["main"] = main_odds(ev)
    d["n_markets"] = sum(len(m["outcomes"]) for m in markets(ev))
    if with_markets:
        d["markets"] = markets(ev)
    return d


# ------------------------------------------------------------------ ставка
def place(db, cat: Catalog, uid: int, legs: Sequence[dict], stake: float,
          accept_changes: bool = False, now: Optional[datetime] = None) -> dict:
    """legs: [{id, key, price?}] — price, который видел игрок: если кэф упал, а
    accept_changes нет — BetError с новыми ценами. Рост кэфа принимаем молча."""
    now = now or datetime.now(timezone.utc)
    if not legs:
        raise BetError("Купон пуст")
    if len(legs) > MAX_LEGS:
        raise BetError(f"Не больше {MAX_LEGS} событий в экспрессе")
    ids = [l.get("id") for l in legs]
    if len(set(ids)) != len(ids):
        raise BetError("Два исхода одного матча в экспресс нельзя — как и в Пари")
    try:
        stake = round(float(stake), 2)
    except (TypeError, ValueError):
        raise BetError("Сумма — число")
    if stake < MIN_STAKE:
        raise BetError(f"Минимальная ставка {MIN_STAKE:g}")
    acc = account(db, uid)
    if stake > acc["balance"] + 1e-9:
        raise BetError(f"На счёте {acc['balance']:.0f} — меньше ставки")
    evs = cat.events(now)
    got, changed = [], {}
    for l in legs:
        ev = evs.get(l.get("id"))
        if ev is None or ev["start_dt"] <= now + timedelta(minutes=1):
            raise BetError("Матч уже начался или снят с линии", {l.get("id"): None})
        if ev["sport"] == "hockey" and str(l.get("key", "")).startswith("reg.team"):
            cat.event(ev["id"], full=True)
        x = outcome(ev, str(l.get("key")))
        if x is None:
            raise BetError("Исход снят с линии", {f"{l.get('id')}|{l.get('key')}": None})
        seen = _p(l.get("price"))
        if seen and x["price"] < seen - 1e-9:
            changed[f"{ev['id']}|{x['key']}"] = x["price"]
        got.append((ev, x, l.get("prob")))
    if changed and not accept_changes:
        raise BetError("Кэф изменился", changed)
    price = 1.0
    for _, x, _prob in got:
        price *= x["price"]
    price = round(min(price, MAX_PRICE), 2)
    cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                     "VALUES (?,?,?,?,?)", (picks._now(), "sandbox", stake, price, str(uid)))
    cid = cur.lastrowid
    for ev, x, prob in got:
        db.execute(
            "INSERT INTO picks (created_at, source, coupon_id, sport, competition, kickoff, home, "
            "away, bet, grp, prob, price, book, stake, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (picks._now(), "sandbox", cid, ev["sport"], ev["league"], ev["start"], ev["home"],
             ev["away"], x["bet"], picks.group_of(x["bet"]), prob, x["price"], BOOK,
             stake if len(got) == 1 else None, f"{uid}|{ev['id']}|{x['key']}|{x['label']}|{x['market']}"))
    db.execute("UPDATE sb_accounts SET balance=balance-? WHERE uid=?", (stake, uid))
    cur = db.execute("INSERT INTO sb_bets (uid, coupon_id, created, stake, price, legs, status) "
                     "VALUES (?,?,?,?,?,?, 'open')", (uid, cid, picks._now(), stake, price, len(got)))
    db.commit()
    return {"bet_id": cur.lastrowid, "price": price, "stake": stake,
            "balance": account(db, uid)["balance"]}


# ------------------------------------------------------------------ расчёт
class MemoResults:
    """Итоги для расчёта днём: сначала ESPN (бесплатно, без лимита), API-Football —
    только за прошедшие дни (кэш навсегда), чтобы не съесть его 100 запросов в сутки."""

    def __init__(self, ttl: float = 1200):
        from .data.results import Results
        self.r, self.ttl, self._m = Results(), ttl, {}

    def _memo(self, key, fn):
        hit = self._m.get(key)
        if hit and time.time() - hit[0] < self.ttl:
            return hit[1]
        v = fn()
        self._m[key] = (time.time(), v)
        return v

    def football_any(self, day: str):
        today = datetime.now(timezone.utc).date().isoformat()
        return self._memo(("fb", day), lambda: self.r.espn_soccer_day(day)
                          or (self.r.football_day(day) if day < today else []))

    def football_stats(self, fid):
        return self.r.football_stats(fid)

    def us_day(self, sport: str, day: str):
        return self._memo((sport, day), lambda: self.r.us_day(sport, day))


def _due(db, now: datetime) -> bool:
    """Есть ли ноги песочницы, чей матч уже точно закончился."""
    edge = (now - timedelta(hours=picks.GRADE_AFTER_H)).isoformat(timespec="seconds")
    return db.execute("SELECT 1 FROM picks WHERE source='sandbox' AND result IS NULL "
                      "AND kickoff <= ? LIMIT 1", (edge,)).fetchone() is not None


def settle(db, res=None, now: Optional[datetime] = None) -> List[dict]:
    """Рассчитать сыгранные ноги и вернуть выигрыши на счета; закрытые ставки."""
    now = now or datetime.now(timezone.utc)
    if _due(db, now):
        picks.grade(db, res or MemoResults(), now)
    closed = []
    for b in db.execute("SELECT * FROM sb_bets WHERE status='open'").fetchall():
        legs = db.execute("SELECT result, price FROM picks WHERE coupon_id=?",
                          (b["coupon_id"],)).fetchall()
        rs = [l["result"] for l in legs]
        if any(r == 0 for r in rs):
            status, payout = "lost", 0.0
        elif any(r is None for r in rs):
            continue
        else:
            k = 1.0
            for l in legs:      # возврат или не нашли итог — нога выпадает (кэф 1)
                k *= l["price"] if l["result"] == 1 else 1.0
            won = any(r == 1 for r in rs)
            status = "won" if won else "void"
            payout = round(b["stake"] * min(k, MAX_PRICE), 2)
        db.execute("UPDATE sb_bets SET status=?, payout=?, settled_at=? WHERE id=?",
                   (status, payout, picks._now(), b["id"]))
        if payout and b["era"] == 0:
            db.execute("UPDATE sb_accounts SET balance=balance+? WHERE uid=?", (payout, b["uid"]))
        closed.append({**dict(b), "status": status, "payout": payout})
    db.commit()
    if closed:
        try:
            from . import advice_journal
            advice_journal.sync(db)
        except Exception as e:
            print(f"advice_journal: {e}")
    return closed


# ------------------------------------------------------------------ просмотр
def _leg_view(r) -> dict:
    parts = (r["note"] or "").split("|")
    return {"home": r["home"], "away": r["away"], "start": r["kickoff"], "sport": r["sport"],
            "league": r["competition"], "bet": r["bet"], "price": r["price"],
            "label": parts[3] if len(parts) > 3 else r["bet"],
            "market": parts[4] if len(parts) > 4 else "",
            "result": r["result"]}


def bets(db, uid: int, status: Optional[str] = None, limit: int = 100) -> List[dict]:
    q = "SELECT * FROM sb_bets WHERE uid=?"
    args: list = [uid]
    if status == "open":
        q += " AND status='open'"
    elif status == "settled":
        q += " AND status!='open'"
    q += " ORDER BY id DESC LIMIT ?"
    out = []
    for b in db.execute(q, args + [limit]).fetchall():
        legs = db.execute("SELECT * FROM picks WHERE coupon_id=? ORDER BY kickoff",
                          (b["coupon_id"],)).fetchall()
        out.append({**dict(b), "legs": [_leg_view(l) for l in legs]})
    return out


def stats(db, uid: int) -> dict:
    rows = db.execute("SELECT * FROM sb_bets WHERE uid=? AND era=0", (uid,)).fetchall()
    done = [r for r in rows if r["status"] != "open"]
    staked = sum(r["stake"] for r in done)
    ret = sum(r["payout"] or 0 for r in done)
    return {"n": len(rows), "open": len(rows) - len(done), "settled": len(done),
            "won": sum(1 for r in done if r["status"] == "won"),
            "staked": staked, "returned": ret, "profit": ret - staked,
            "roi": (ret - staked) / staked if staked else None,
            "in_play": sum(r["stake"] for r in rows if r["status"] == "open")}


def leaders(db) -> List[dict]:
    out = []
    for a in db.execute("SELECT * FROM sb_accounts").fetchall():
        s = stats(db, a["uid"])
        lab = a["uid"] in LAB or a["uid"] in LAB_NHL
        if a["uid"] != CLAUDE and not lab and not s["n"] and a["balance"] == START:
            continue
        if lab and not s["n"]:
            continue
        out.append({"uid": a["uid"], "name": a["name"], "balance": a["balance"], "lab": lab,
                    "total": a["balance"] + s["in_play"], **s})
    # лаборатория — отдельно и по ROI: у неё свой большой счёт, сравнивать балансы нельзя
    return sorted(out, key=lambda x: (x["lab"], -(x["roi"] or 0) if x["lab"] else -x["total"]))


# ------------------------------------------------------------------ Claude
def _match_event(evs: Dict[str, dict], home: str, away: str, kickoff: str) -> Optional[dict]:
    from .coupon import team_score
    try:
        ko = datetime.fromisoformat((kickoff or "").replace("Z", "+00:00"))
    except ValueError:
        ko = None
    best, best_s = None, 0.0
    for e in evs.values():
        if ko is not None and abs((e["start_dt"] - ko).total_seconds()) > 3 * 3600:
            continue
        s = min(team_score(e["home"], home), team_score(e["away"], away))
        if s > best_s:
            best, best_s = e, s
    return best if best_s >= 0.6 else None


def _find_outcome(ev: dict, bet: str) -> Optional[dict]:
    """Исход линии, который рассчитывается так же, как ставка из архива."""
    from .coupon import CouponError, parse_bet
    norm = lambda s: s.lower().replace("ё", "е").replace("(", "").replace(")", "").split()
    want = norm(bet)
    for m in markets(ev):
        for x in m["outcomes"]:
            if norm(x["bet"]) == want:
                return {**x, "market": m["title"]}
    if ev["sport"] != "football":
        return None
    try:     # «П2 (Челси)», «ТБ (2.5)» — сравним по смыслу на сетке счетов
        d = {"home": ev["home"], "away": ev["away"]}
        legs = parse_bet(bet, d)
    except CouponError:
        return None
    if len(legs) != 1 or legs[0].score is None:
        return None
    grid = [(i, j) for i in range(7) for j in range(7)]
    sig = [legs[0].score(i, j) for i, j in grid]
    for m in markets(ev):
        for x in m["outcomes"]:
            try:
                l2 = parse_bet(x["bet"], d)
            except CouponError:
                continue
            if len(l2) == 1 and l2[0].score is not None and \
                    [l2[0].score(i, j) for i, j in grid] == sig:
                return {**x, "market": m["title"]}
    return None


def autobet(db, cat: Catalog, now: Optional[datetime] = None) -> int:
    """Счёт Claude ставит одинаром каждый новый совет бота VALUE/PLAY по линии
    Пари (один раз на совет; только если исход есть в линии и матч не начался)."""
    now = now or datetime.now(timezone.utc)
    db.execute("CREATE TABLE IF NOT EXISTS sb_autobet (pick_id INTEGER PRIMARY KEY)")
    rows = db.execute("SELECT * FROM picks WHERE source='footy' AND status IN ('VALUE','PLAY') "
                      "AND result IS NULL AND id NOT IN (SELECT pick_id FROM sb_autobet)").fetchall()
    if not rows:
        return 0
    evs = cat.events(now)
    n = 0
    for r in rows:
        db.execute("INSERT OR IGNORE INTO sb_autobet VALUES (?)", (r["id"],))
        ev = _match_event(evs, r["home"], r["away"], r["kickoff"])
        x = _find_outcome(ev, r["bet"]) if ev else None
        if x is None:
            continue
        try:
            place(db, cat, CLAUDE, [{"id": ev["id"], "key": x["key"]}], AUTOBET_STAKE,
                  accept_changes=True, now=now)
            n += 1
        except BetError as e:
            print(f"sandbox autobet {r['home']}-{r['away']}: {e}")
    db.commit()
    if n:
        try:
            from . import advice_journal
            advice_journal.sync(db)
        except Exception as e:
            print(f"advice_journal: {e}")
    return n


# ------------------------------------------------------------------ лаборатория
# Тестовые счета Claude по рынкам: на КАЖДЫЙ разобранный ботом матч ставят на все
# линии рынка с шансом LAB_P_LO…LAB_P_HI по текущей цене Пари — без отбора.
# Сумма — 10% от баланса счёта (потолок, меньше можно), лимита снизу нет.
# Через пару недель видно, где (рынок × шанс × перевес) ставки по Пари реально
# в плюсе, а где модель или линия ошибаются. Отчёт — lab_report().
LAB = {-10: ("🧪 Тест: Ж/К", "cards", None), -11: ("🧪 Тест: ТБ голов", "goals", "ТБ"),
       -12: ("🧪 Тест: ТМ голов", "goals", "ТМ"), -13: ("🧪 Тест: угловые", "corners", None)}
# НХЛ: рынки основного времени Пари (как она их считает) + победа с ОТ.
# «Ничья в осн. время» = матч уйдёт в овертайм/буллиты.
LAB_NHL = {-20: ("🧪 НХЛ: тоталы", ("regtot",)), -21: ("🧪 НХЛ: форы", ("regsp",)),
           -22: ("🧪 НХЛ: исход осн. время", ("reg1x2:home", "reg1x2:away", "regdc:1X", "regdc:X2")),
           -23: ("🧪 НХЛ: ОТ/буллиты (ничья в осн. время)", ("reg1x2:draw", "regdc:12")),
           -24: ("🧪 НХЛ: победа с ОТ", ("ml",)), -25: ("🧪 НХЛ: инд. тоталы", ("team",))}
LAB_START = 10_000.0
LAB_P_LO, LAB_P_HI = 0.40, 0.92
_LAB_CAT: Optional["Catalog"] = None


def lab_enabled() -> bool:
    return bool(os.environ.get("FOOTY_LAB", "1"))


def _lab_stake(db, uid: int) -> float:
    """10% от баланса счёта лаборатории — потолок, меньше можно.
    Итог ниже 100 — ставки нет; баланс в минусе — тоже (счёт показывает,
    что рынок слил)."""
    stake = account(db, uid)["balance"] * 0.10
    return stake if stake >= 100 else 0.0


def lab_record(d: dict, db=None, cat=None, now: Optional[datetime] = None) -> int:
    """Ставки лаборатории по разбору матча (бот его уже посчитал — кредиты не нужны).
    Одна ставка на линию на счёт; матч должен быть в линии Пари и ещё не начаться."""
    global _LAB_CAT
    if not lab_enabled() or not d.get("home") or not d.get("kickoff"):
        return 0
    from .service import market_rows
    from .cards import bet_name
    db = db or connect()
    if cat is None:
        _LAB_CAT = _LAB_CAT or Catalog()
        cat = _LAB_CAT
    now = now or datetime.now(timezone.utc)
    ev = _match_event(cat.events(now), d["home"], d["away"], d["kickoff"])
    if ev is None:
        return 0
    n = 0
    for uid, (name, group, side) in LAB.items():
        account(db, uid)
        for r in market_rows(d):
            if r["group"] != group or not (LAB_P_LO <= r["prob"] <= LAB_P_HI):
                continue
            if side and not r["label"].startswith(side):
                continue
            x = _find_outcome(ev, bet_name(r["label"], r.get("side")))
            if x is None:
                continue
            tag = f"{uid}|{ev['id']}|{x['key']}|%"
            if db.execute("SELECT 1 FROM picks WHERE source='sandbox' AND note LIKE ?",
                          (tag,)).fetchone():
                continue
            try:
                place(db, cat, uid, [{"id": ev["id"], "key": x["key"], "prob": r["prob"]}],
                      _lab_stake(db, uid), accept_changes=True, now=now)
                n += 1
            except BetError:
                continue
    return n


def _nhl_key(key: tuple) -> Optional[str]:
    """Ключ рынка разбора НХЛ -> ключ исхода песочницы (линия Пари)."""
    k = key[0]
    if k == "ml":
        return f"ml.{key[1]}"
    if k == "reg1x2":
        return f"reg.1x2.{key[1]}"
    if k == "regdc":
        return f"reg.dc.{key[1]}"
    if k == "regtot":
        return f"reg.totals.{key[2]}.{key[1]}"
    if k == "regsp":
        return f"reg.spreads.{key[1]}.{key[2]}"
    if k == "team":
        return f"reg.team{'1' if key[1] == 'home' else '2'}.{key[3]}.{key[2]}"
    return None


def _nhl_lab_for(key: tuple) -> Optional[int]:
    for uid, (_, kinds) in LAB_NHL.items():
        for kd in kinds:
            k, _, sub = kd.partition(":")
            if key[0] == k and (not sub or key[1] == sub):
                return uid
    return None


def lab_record_us(v, db=None, cat=None, now: Optional[datetime] = None) -> int:
    """НХЛ: ставки лаборатории по разбору матча — каждая линия основного времени
    (и победа с ОТ) с честным шансом LAB_P_LO…LAB_P_HI по текущей цене Пари."""
    global _LAB_CAT
    if not lab_enabled():
        return 0
    g = v.game
    db = db or connect()
    if cat is None:
        _LAB_CAT = _LAB_CAT or Catalog()
        cat = _LAB_CAT
    now = now or datetime.now(timezone.utc)
    ev = _match_event({k: e for k, e in cat.events(now).items() if e["sport"] == "hockey"},
                      g.home, g.away, g.start)
    if ev is None:
        return 0
    if any(b.key[0] == "team" for b in v.bets):
        cat.event(ev["id"], full=True)        # инд. тоталы — из росписи матча
    n = 0
    for b in v.bets:
        uid, sk = _nhl_lab_for(b.key), _nhl_key(b.key)
        if uid is None or sk is None or not (LAB_P_LO <= b.prob <= LAB_P_HI):
            continue
        if outcome(ev, sk) is None:
            continue
        account(db, uid)
        tag = f"{uid}|{ev['id']}|{sk}|%"
        if db.execute("SELECT 1 FROM picks WHERE source='sandbox' AND note LIKE ?",
                      (tag,)).fetchone():
            continue
        try:
            place(db, cat, uid, [{"id": ev["id"], "key": sk, "prob": b.prob}],
                  _lab_stake(db, uid), accept_changes=True, now=now)
            n += 1
        except BetError:
            continue
    return n


def lab_report(db) -> str:
    """Что заходит: по счёту-рынку, шансу и перевесу по цене Пари на момент ставки."""
    uids = tuple(LAB) + tuple(LAB_NHL)
    rows = db.execute(
        "SELECT p.*, b.uid FROM picks p JOIN sb_bets b ON b.coupon_id = p.coupon_id "
        f"WHERE p.source='sandbox' AND b.uid IN ({','.join('?' * len(uids))}) "
        "AND p.prob IS NOT NULL", uids).fetchall()
    done = [r for r in rows if r["result"] is not None and r["result"] >= 0]
    out = [f"🧪 Лаборатория: ставок {len(rows)}, рассчитано {len(done)} "
           f"(10% от счёта; цена Пари)"]

    def line(name, rs):
        if not rs:
            return None
        n = len(rs)
        won = sum(1.0 if r["result"] == 1 else 0.0 for r in rs)
        push = sum(1 for r in rs if r["result"] == 0.5)
        # шанс целых линий — без учёта возврата, поэтому и заход — среди ставок без возврата
        dec = [r for r in rs if r["result"] != 0.5] or rs
        exp = sum(r["prob"] for r in dec)
        ret = sum(r["price"] if r["result"] == 1 else 1.0 if r["result"] == 0.5 else 0.0 for r in rs)
        return (f"{name:<22} {n:>4} | зашло {won / len(dec) * 100:3.0f}% "
                f"(ждали {exp / len(dec) * 100:3.0f}%)"
                f"{f' возвр {push}' if push else ''} | ROI {(ret - n) / n * 100:+6.1f}%")
    names = {**{u: x[0] for u, x in LAB.items()}, **{u: x[0] for u, x in LAB_NHL.items()}}
    for uid, name in names.items():
        rs = [r for r in done if r["uid"] == uid]
        if not rs:
            continue
        out += ["", name, line("всего", rs)]
        for lo, hi in ((0.40, 0.50), (0.50, 0.55), (0.55, 0.65), (0.65, 0.75), (0.75, 0.93)):
            x = line(f"шанс {lo * 100:.0f}–{hi * 100:.0f}%", [r for r in rs if lo <= r["prob"] < hi])
            if x:
                out.append(x)
        for lo, hi, nm in ((-1, -0.05, "Пари режет >5%"), (-0.05, -0.02, "режет 2–5%"),
                           (-0.02, 0.01, "около честной"), (0.01, 9, "выше честной")):
            x = line(nm, [r for r in rs if lo <= r["prob"] * r["price"] - 1 < hi])
            if x:
                out.append(x)
    if len(done) < 100:
        out.append("\nДо ~100 рассчитанных ставок на рынок выводы — шум.")
    return "\n".join(x for x in out if x is not None)


# ------------------------------------------------------------------ советы бота/Claude в линии
ADVICE_STATUSES = ("VALUE", "PLAY", "LEAN")
_ADVICE: dict = {"t": -1e18, "v": {}}


def _outcome_for_pick(ev: dict, bet: str, home: str, away: str) -> Optional[dict]:
    """Исход линии под ставку архива; англ. названия команд подменяются названиями Пари."""
    x = _find_outcome(ev, bet)
    if x is None:
        b = bet
        for mine, theirs in ((home, ev["home"]), (away, ev["away"])):
            if mine and mine in b:
                b = b.replace(mine, theirs)
        if b != bet:
            x = _find_outcome(ev, b)
    return x


def advice(db, cat: "Catalog", ttl: float = 120, now: Optional[datetime] = None) -> Dict[str, list]:
    """{id события: [совет, ...]} — открытые советы архива (VALUE/МОЖНО/LEAN) на матчи линии,
    с ценой Пари сейчас и вердиктом. Кэш ttl секунд."""
    if time.time() - _ADVICE["t"] < ttl:
        return _ADVICE["v"]
    now = now or datetime.now(timezone.utc)
    evs = cat.events(now)
    q = ",".join("?" * len(ADVICE_STATUSES))
    rows = db.execute(f"SELECT * FROM picks WHERE source='footy' AND result IS NULL AND status IN ({q}) "
                      "ORDER BY id DESC", ADVICE_STATUSES).fetchall()
    out: Dict[str, list] = {}
    seen = set()
    for r in rows:
        if len(r["kickoff"] or "") > 10:
            try:
                if datetime.fromisoformat(r["kickoff"].replace("Z", "+00:00")) <= now:
                    continue
            except ValueError:
                pass
        sport = r["sport"] or "football"
        ev = _match_event({k: e for k, e in evs.items() if e["sport"] == sport},
                          r["home"], r["away"], r["kickoff"] or "")
        if ev is None:
            continue
        x = _outcome_for_pick(ev, r["bet"], r["home"], r["away"])
        if x is None or (ev["id"], x["key"]) in seen:
            continue
        seen.add((ev["id"], x["key"]))
        p = r["prob"]
        e = p * x["price"] - 1 if p else None
        if e is None:
            verdict = "сверь кэф"
        elif e >= 0.01:
            verdict = "✅ ставь"
        elif e >= -0.02:
            verdict = "🟡 можно, одинаром"
        else:
            verdict = f"⏳ ждём от {1.01 / p:.2f}"
        out.setdefault(ev["id"], []).append({
            "key": x["key"], "label": x["label"], "market": x["market"], "price": x["price"],
            "prob": p, "need": round(1.01 / p, 2) if p else None,
            "ev": round(e, 4) if e is not None else None, "status": r["status"], "verdict": verdict,
            "ok": e is not None and e >= -0.02})
    for lst in out.values():          # сначала то, что можно ставить сейчас, потом — по шансу
        lst.sort(key=lambda a: (not a["ok"], -(a["prob"] or 0)))
    _ADVICE.update(t=time.time(), v=out)
    return out
