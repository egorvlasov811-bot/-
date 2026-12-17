"""Конструктор экспрессов из периодных ног NHL через JOINT-вероятность.

Ноги: extra_lines (ИТБ/форы/тоталы p1/p2) + nhl_lines ptot (ТБ 0.5 p1),
последняя котировка на исход, только будущие матчи. Вероятность ноги —
rolling-оценка с гейтами (rolling_form), fallback — fair линии.

Корреляция: все ноги одного типа (например, все over 1-го периода) —
ВЫСОКАЯ: joint ≈ min(ноги)·0.9, НЕ произведение; разные типы — НИЗКАЯ:
произведение; смешанные — произведение со штрафом 0.95 за каждую
одноимённую пару. Правила: ≤3 ног, ≤2 одного типа, ≤2 на одну команду
(фактор); размер экспресса — ОДНА ставка 0.5–1% банка; joint EV < 0 →
экспресс не предлагается (разбить на ординары). Ничего не ставит.
"""
from __future__ import annotations

import itertools
from datetime import datetime, timezone
from typing import List, Optional

MAX_LEGS = 3
MAX_SAME_TYPE = 2
MAX_PER_TEAM = 2
HIGH_CORR_COEF = 0.9
MIXED_PAIR_PENALTY = 0.95
STAKE_LO, STAKE_HI = 0.005, 0.01
POOL = 12
TOP = 3


def period_legs(db, now: Optional[datetime] = None, window: int = 8) -> List[dict]:
    from . import rolling_form
    now = now or datetime.now(timezone.utc)
    iso = now.isoformat(timespec="seconds")
    legs: List[dict] = []
    seen = set()
    try:
        rows = db.execute(
            "SELECT * FROM extra_lines WHERE sport='hockey' AND ru IS NOT NULL "
            "AND fair IS NOT NULL AND start > ? ORDER BY taken_at DESC", (iso,)).fetchall()
    except Exception:
        rows = []
    for r in rows:
        k = (r["game_id"], r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        legs.append({"home": r["home"], "away": r["away"], "start": r["start"],
                     "market": r["market"], "side": r["side"], "point": r["point"],
                     "fair": r["fair"], "ru": r["ru"], "src": "extra_lines"})
    try:
        rows = db.execute(
            "SELECT l.market, l.side, l.point, l.fair, l.ru, s.game_id, s.home, s.away, s.start "
            "FROM nhl_lines l JOIN nhl_snapshots s ON s.id = l.snapshot_id "
            "WHERE l.market='ptot' AND l.ru IS NOT NULL AND l.fair IS NOT NULL "
            "AND s.start > ? ORDER BY s.id DESC", (iso,)).fetchall()
    except Exception:
        rows = []
    for r in rows:
        k = (r["game_id"], "ptot", r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        legs.append({"home": r["home"], "away": r["away"], "start": r["start"],
                     "market": "ptot", "side": r["side"], "point": r["point"],
                     "fair": r["fair"], "ru": r["ru"], "src": "nhl_lines"})
    out = []
    for leg in legs:
        est = None
        try:
            est = rolling_form.leg_estimate(db, leg, leg["home"], leg["away"], window)
        except Exception:
            est = None
        from . import value_bets as vb
        # p ноги — СЫРАЯ (rolling/fair): применяем тот же де-байас верхнего
        # бакета (≥80% → −3 п.п.), что и в stake.recommend/vbank.stake_for,
        # ДО расчёта joint. Joint из уже де-байасированных ног повторно не
        # де-байасим (debias=False ниже).
        p = vb.debias(est["adj"] if est else leg["fair"])
        parsed = rolling_form._parse_leg(leg, leg["home"], leg["away"])
        if parsed is None or p is None or p < 0.05 or not leg["ru"]:
            continue        # fair=0 (Pinnacle не дал период) и без rolling — не нога
        kind, period, team, ou, point = parsed
        leg.update({"p": p, "rolling": est,
                    "type_key": (kind, period, ou),
                    "teams": (team,) if team else (leg["home"], leg["away"]),
                    "ev": p * leg["ru"] - 1})
        out.append(leg)
    out.sort(key=lambda l: -l["ev"])
    return out


def joint_prob(legs: List[dict]) -> tuple:
    """(joint, корреляция). Один тип — min·0.9; разные — произведение;
    смешанные — произведение со штрафом за одноимённые пары."""
    ps = [l["p"] for l in legs]
    types = [l["type_key"] for l in legs]
    if len(set(types)) == 1:
        return min(ps) * HIGH_CORR_COEF, "высокая"
    same_pairs = sum(1 for a, b in itertools.combinations(types, 2) if a == b)
    if same_pairs == 0:
        j = 1.0
        for p in ps:
            j *= p
        return j, "низкая"
    j = 1.0
    for p in ps:
        j *= p
    return j * MIXED_PAIR_PENALTY ** same_pairs, "смешанная"


def _ok(legs: List[dict]) -> bool:
    if len(legs) > MAX_LEGS:
        return False
    types: dict = {}
    teams: dict = {}
    for l in legs:
        types[l["type_key"]] = types.get(l["type_key"], 0) + 1
        if types[l["type_key"]] > MAX_SAME_TYPE:
            return False
        for t in l["teams"]:
            teams[t] = teams.get(t, 0) + 1
            if teams[t] > MAX_PER_TEAM:
                return False
    return True


def build(db, window: int = 8, max_legs: int = MAX_LEGS,
          now: Optional[datetime] = None) -> dict:
    from . import stake
    legs = period_legs(db, now=now, window=window)[:POOL]
    cands, rejected = [], 0
    for n in range(2, min(max_legs, MAX_LEGS) + 1):
        for combo in itertools.combinations(legs, n):
            if not _ok(list(combo)):
                continue
            j, corr = joint_prob(list(combo))
            odds = 1.0
            for l in combo:
                odds *= l["ru"]
            ev = j * odds - 1
            if ev < 0:
                rejected += 1       # joint EV < 0 → разбить на ординары
                continue
            # p ног уже де-байасирован выше (period_legs, ≥80% → −3 п.п.);
            # joint — произведение/min скорректированных ног, не дублируем
            rec = stake.recommend(j, odds, mode="kelly", debias=False)
            pct = min(STAKE_HI, max(STAKE_LO, rec["pct"]))
            cands.append({"legs": list(combo), "joint": j, "corr": corr,
                          "odds": round(odds, 3), "ev": ev,
                          "stake_pct": pct,
                          "stake_text": f"{pct * 100:.1f}% банка (одна ставка)"})
    cands.sort(key=lambda c: -c["ev"])
    return {"candidates": cands[:TOP], "pool": len(legs),
            "rejected_negative_joint": rejected, "window": window}


def render(rep: dict) -> str:
    lines = [f"🧩 КОМБО NHL (периодные ноги, окно {rep['window']} матчей, "
             f"пул {rep['pool']} ног)"]
    if not rep["candidates"]:
        lines.append("Кандидатов нет: joint EV < 0 после поправки на корреляцию "
                     f"(отклонено {rep['rejected_negative_joint']}) — разбейте на ординары "
                     "или дождитесь снимков с периодными линиями.")
        return "\n".join(lines)
    for i, c in enumerate(rep["candidates"], 1):
        lines.append(f"{i}. joint {c['joint'] * 100:.1f}% · корреляция ног: {c['corr']} · "
                     f"кэф {c['odds']:.2f} · EV {c['ev'] * 100:+.1f}% · "
                     f"стейк {c['stake_text']}")
        for l in c["legs"]:
            basis = ""
            if l.get("rolling"):
                r = l["rolling"]
                basis = (f" [основание: окно {r['window']} матчей, тренд {r['trend']}"
                         + (", гейты: " + "; ".join(r["gates"]) if r["gates"] else "") + "]")
            lines.append(f"   ▸ {l['home']}–{l['away']}: {l['market']} {l['side']} "
                         f"{l['point']} @ {l['ru']:.2f} · p {l['p'] * 100:.1f}%{basis}")
    lines.append("Размер экспресса — одна ставка 0.5–1% банка; joint учитывает "
                 "корреляцию (один тип — min·0.9, не произведение). Не автоставка.")
    return "\n".join(lines)
