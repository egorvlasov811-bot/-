"""Отдельный контур value betting: поиск валуев по снимкам линий НХЛ/НБА.

Критерии отбора (институциональное ТЗ, Блок 2):
  - EV = (fair * best - 1.0) >= 3%
  - best IS NOT NULL AND best > 1.0
  - только будущие матчи, последний снимок на игру (DISTINCT-фильтр дублей)

Риск-менеджмент:
  - EV > 4%  -> 0.7% банка
  - EV 3–4%  -> 0.5% банка
  - EV < 3%  -> 0.3% банка (высокорисковые андердоги; в find() не попадают)
  - 2 луза подряд (одинары + экспрессы вместе) -> СТОП на день
  - экспрессы (express.build_value_expresses): только двойники/тройники,
    EV каждой ноги ≥ 4%, комбинированный EV ≥ 6%, ¼ Келли с потолком
    0.5% / 0.3% банка; стоп-лист ноги аннулирует весь экспресс

Ставки пишутся купонами source='value' в общий архив — рассчитываются
тем же picks.grade (источник-агностичен), в разрезы банка/песочницы
не входят.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

MIN_EV = 0.03
STAKE_TIERS = ((0.04, 0.007), (0.03, 0.005), (0.0, 0.003))   # (порог EV, % банка)
STOP_AFTER_LOSSES = 2
BANK = 20000.0            # база для расчёта % ставки: 0.5% = 100 — минимум контура
SPORTS = {"NHL": ("nhl_lines", "nhl_snapshots"),
          "NBA": ("nba_lines", "nba_snapshots"),
          "KHL": ("khl_lines", "khl_snapshots")}   # КХЛ: каркас, линия появится с покрытием API

# Фильтр рассылки — как у карточек дашборда: коридор цены ставки 1.2–1.8,
# EV ≥ +1% после де-байаса верхнего бакета (шанс ≥80% → −3 п.п.),
# стоп-лист: star_out, минусовые форы, всё от 2.00+.
CORRIDOR_LO, CORRIDOR_HI = 1.2, 1.8
FILTER_MIN_EV = 0.01
DEBIAS_PROB, DEBIAS_PP = 0.80, 0.03


def stake_pct(ev: float) -> float:
    """Доля банка по EV: >4% -> 0.7%, 3–4% -> 0.5%, ниже -> 0.3%."""
    for threshold, pct in STAKE_TIERS:
        if ev >= threshold:
            return pct
    return STAKE_TIERS[-1][1]


def stake_size(ev: float, bank: float = BANK) -> float:
    return round(bank * stake_pct(ev), 2)


def debias(prob: float, shifts: Optional[dict] = None) -> float:
    """Де-байас по бакетам из калибровки НА ВСЕХ ИСХОДАХ (model_audit.
    bucket_shifts): исход не зависит от отбора модели → не circular.
    Значимый бакет (n≥30) — сдвиг Δ (capped ±5 п.п.); пока данных по бакету
    нет — защитный де-байас −3 п.п. на ≥80%. shifts можно передать явно
    (тесты/комбо); иначе кэш model_audit.shifts_cached (5 мин)."""
    from . import model_audit as ma
    if shifts is None:
        shifts = ma.shifts_cached()
    lab = ma.bucket_label(prob)
    if lab in shifts:
        return min(1.0, max(0.0, prob + shifts[lab]))
    return max(0.0, prob - DEBIAS_PP) if prob >= DEBIAS_PROB else prob


def _star_out_blocked(db, r: dict) -> bool:
    if r["league"] != "NHL":
        return False
    try:
        from . import hockey_factors as hf
        return bool(hf.star_out(db, r["home"]) or hf.star_out(db, r["away"]))
    except Exception:
        return False


def apply_card_filter(db, rows: List[dict]) -> tuple:
    """Фильтр «как у карточек»: коридор 1.2–1.8 по цене ставки (Пари, иначе
    best), EV ≥ +1% после де-байаса, стоп-лист (star_out, минусовые форы,
    кэф ≥2.00). Возвращает (валуи, лотереи, переоценка): лотереи — вне
    коридора/от 2.00, но с EV ≥3%; переоценка — ноги в гейт-бакете
    reliability (Δ≤−3 п.п., CLV real_bets не подтверждён) — не для банка.
    Бейдж недооценённого бакета (Δ>+5 п.п.) — только отображение, стейк не
    меняет (model_audit.rules)."""
    passed: List[dict] = []
    lottery: List[dict] = []
    for r in rows:
        if r["market"] in ("spreads", "regsp") and r["point"]:
            try:
                if float(r["point"]) < 0:
                    continue                    # минусовые форы — стоп-лист
            except ValueError:
                pass
        if _star_out_blocked(db, r):
            continue
        price = r.get("ru") or r["odds"]
        if not (CORRIDOR_LO <= price <= CORRIDOR_HI):
            if r["ev"] >= MIN_EV:
                lottery.append({**r, "odds": price})
            continue
        p = debias(r["prob"])
        ev = p * price - 1
        if ev >= FILTER_MIN_EV:
            passed.append({**r, "odds": price, "ru": price, "prob": p,
                           "prob_raw": r["prob"], "ev": ev,
                           "stake_pct": stake_pct(ev)})
    from . import model_audit as ma
    rules = ma.rules(db)
    kept: List[dict] = []
    gated: List[dict] = []
    for r in passed:
        g = ma.gate_for(rules, r["prob_raw"])
        if g:
            gated.append({**r, "gate": g})
            continue
        badge = ma.badge_for(rules, r["prob_raw"])
        kept.append({**r, "badge": badge} if badge else r)
    return kept, lottery[:5], gated


def find(db, min_ev: float = MIN_EV, limit: int = 10,
         sport: Optional[str] = None, now: Optional[datetime] = None) -> List[dict]:
    """Валуи на будущие матчи из последних снимков (последний снимок на игру).

    sport — 'nhl' / 'nba' (или 'NHL' / 'NBA'); None — все виды из SPORTS."""
    out: List[dict] = []
    now = now or datetime.now(timezone.utc)
    sports = {k: v for k, v in SPORTS.items()
              if sport is None or k.lower() == sport.lower()}
    for league, (l_t, s_t) in sports.items():
        try:
            rows = db.execute(
                f"SELECT DISTINCT s.start, s.home, s.away, l.market, l.side, l.point, "
                f"l.fair, l.best, l.ru FROM {l_t} l JOIN {s_t} s ON l.snapshot_id = s.id "
                f"WHERE (l.fair * l.best - 1.0) >= ? AND l.best IS NOT NULL AND l.best > 1.0 "
                f"AND s.start >= ? AND s.id IN (SELECT MAX(id) FROM {s_t} GROUP BY game_id) "
                f"ORDER BY (l.fair * l.best - 1.0) DESC LIMIT ?",
                (min_ev, now.isoformat(), limit)).fetchall()
        except Exception:
            continue            # таблиц вида спорта нет — пропускаем
        for r in rows:
            ev = r["fair"] * r["best"] - 1.0
            out.append({"league": league, "start": r["start"], "home": r["home"],
                        "away": r["away"], "market": r["market"], "side": r["side"],
                        "point": r["point"], "prob": r["fair"], "odds": r["best"],
                        "ru": r["ru"], "ev": ev, "stake_pct": stake_pct(ev)})
    out.sort(key=lambda r: -r["ev"])
    return out


def find_decayed(db, limit: int = 5) -> List[dict]:
    """Были валуем (EV ≥3% на каком-то снимке), а на последнем EV упал <2%.
    Возвращает список с полем decay_from — лучший кэф, который был."""
    out: List[dict] = []
    now = datetime.now(timezone.utc).isoformat()
    for league, (l_t, s_t) in SPORTS.items():
        try:
            rows = db.execute(
                f"SELECT s.start, s.home, s.away, l.market, l.side, l.point, l.fair, "
                f"l.best, s.id AS sid, (SELECT MAX(id) FROM {s_t} s2 WHERE s2.game_id = "
                f"s.game_id) AS latest FROM {l_t} l JOIN {s_t} s ON l.snapshot_id = s.id "
                f"WHERE l.best IS NOT NULL AND s.start >= ?", (now,)).fetchall()
        except Exception:
            continue
        seen: dict = {}
        for r in rows:
            k = (r["home"], r["away"], r["market"], r["side"], r["point"])
            e = r["fair"] * r["best"] - 1.0 if r["fair"] and r["best"] else -1.0
            cur = seen.setdefault(k, {"start": r["start"], "home": r["home"],
                                      "away": r["away"], "market": r["market"],
                                      "side": r["side"], "point": r["point"],
                                      "best_ev": -1.0, "now_ev": None, "best": None})
            if e > cur["best_ev"]:
                cur["best_ev"], cur["best"] = e, r["best"]
            if r["sid"] == r["latest"]:
                cur["now_ev"] = e
        for c in seen.values():
            if c["now_ev"] is not None and c["best_ev"] >= MIN_EV and c["now_ev"] < 0.02:
                out.append({"league": league, "start": c["start"], "home": c["home"],
                            "away": c["away"], "market": c["market"], "side": c["side"],
                            "point": c["point"], "odds": c["best"], "ev": c["now_ev"],
                            "decay_from": c["best"]})
    return out[:limit]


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
    """Ставит найденные валуи одинарами; лимит дня снят, остаётся СТОП
    после двух лузов подряд. Возвращает число ставок."""
    from . import picks
    now = now or datetime.now(timezone.utc)
    day = now.date().isoformat()
    if _stopped_today(db, day):
        return 0
    placed = 0
    for r in (rows if rows is not None else find(db)):
        if r["league"] == "KHL":
            continue                # КХЛ: нет бесплатного источника итогов — не автоставим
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


# ---------------------------------------------------------- value-экспрессы
def _express_blocked_matches(db, rows: List[dict]) -> List[tuple]:
    """Стоп-лист ног: травмы/состава (NBA), неподтверждённые вратари (NHL),
    когортный аудит (review.blocked_segments)."""
    from . import express as ex, picks
    blocked: List[tuple] = []
    for r in rows:
        grp = picks.group_of(bet_label(r))
        try:
            from . import review
            if review.is_blocked(db, grp, r["prob"]):
                blocked.append((r["home"], r["away"]))
        except Exception:
            pass
    try:
        for r in db.execute("SELECT DISTINCT home, away FROM nba_picks "
                            "WHERE confidence LIKE '%под вопросом%'").fetchall():
            blocked.append((r["home"], r["away"]))
    except Exception:
        pass
    return blocked


def find_value_expresses(db, *, max_legs: int = 3, min_leg_ev: float = 0.04,
                         min_combined_ev: float = 0.06, sport: Optional[str] = None,
                         limit: int = 20, now: Optional[datetime] = None):
    """Двойники и тройники из топ-валуев ординаров (EV ноги ≥4%, общий EV ≥6%)."""
    from . import express as ex, model_audit as ma
    rows = find(db, min_ev=min_leg_ev, limit=max(limit, 30), sport=sport, now=now)
    rows = [r for r in rows if r["league"] != "KHL"]   # КХЛ без итогов — не в экспрессах
    rules = ma.rules(db)                               # гейт reliability по сырому p
    rows = [r for r in rows if not ma.gate_for(rules, r["prob"])]
    return ex.build_value_expresses(
        rows, max_legs=max_legs, min_leg_ev=min_leg_ev,
        min_combined_ev=min_combined_ev, now=now,
        blocked_matches=_express_blocked_matches(db, rows), decayed=find_decayed(db))


def place_expresses(db, exps=None, bank: float = BANK,
                    now: Optional[datetime] = None, max_place: int = 2, **kw) -> int:
    """Записывает лучшие value-экспрессы купонами source='value' (note='express2/3').

    Общий с ординарами стоп-правило: 2 луза подряд (экспресс + ординар = 2) —
    день закрыт. Возвращает число записанных экспрессов."""
    from . import picks
    now = now or datetime.now(timezone.utc)
    if _stopped_today(db, now.date().isoformat()):
        return 0
    if exps is None:
        exps = find_value_expresses(db, now=now, **kw)
    placed = 0
    for e in exps:
        if placed >= max_place:
            break
        stake = round(bank * e.stake_pct, 2)
        if stake < min(100.0, round(bank * 0.003, 2)):
            continue                # на банке 20 000 тройник 0.3% = 60 ₽ — разрешён
        sig = tuple(sorted((l.home, l.away, l.label()) for l in e.legs))
        existing = {tuple(sorted((r["home"], r["away"], r["bet"]) for r in db.execute(
            "SELECT home, away, bet FROM picks WHERE coupon_id=?", (d["id"],)).fetchall()))
            for d in db.execute("SELECT c.id FROM coupons c WHERE c.source='value' "
                                "AND c.note=? AND substr(c.created_at,1,10)=?",
                                (f"express{e.n_legs}", now.date().isoformat())).fetchall()}
        if sig in existing:
            continue
        cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                         "VALUES (?,?,?,?,?)",
                         (picks._now(), "value", stake, round(e.odds, 3),
                          f"express{e.n_legs}"))
        cid = cur.lastrowid
        for l in e.legs:
            picks.add_pick(db, source="value", coupon_id=cid,
                           sport="hockey" if l.league == "NHL" else "basketball",
                           home=l.home, away=l.away, kickoff=l.start,
                           bet=l.label(), prob=l.prob, price=l.odds, status="VALUE")
        placed += 1
    db.commit()
    return placed
