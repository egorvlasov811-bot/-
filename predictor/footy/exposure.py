"""Дневная экспозиция с учётом корреляции ставок (только риск-слой).

Эффективная экспозиция = sqrt( Σ stake_i² + 2·Σ_{i<j} rho_ij·stake_i·stake_j )
— стандартная дисперсия портфеля. Корреляции по умолчанию:
  * rho=0.5 — одинаковые рынки одного дня (спорт, тип рынка, сторона
    over/under): все ИТБ over одного дня считаются коррелированными;
  * rho=0.2 — разные рынки того же спорта;
  * rho=0.0 — разные спорты.

Ставки — real_bets за день (открытые и закрытые) или ноги vbank (--source).
Доли stakes — в % банка (real_bets.stake_pct уже доля). Сравнение с дневным
лимитом (settings exposure_limit, деф. 5% банка) и стоп-правилом «2 луза
подряд». Ничего не ставит, EV/вероятности не меняет.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MSK = timezone(timedelta(hours=3))
RHO_SAME = 0.5            # одинаковые рынки (спорт, тип, over/under) одного дня
RHO_SAME_SPORT = 0.2      # разные рынки того же спорта
RHO_CROSS = 0.0           # разные спорты
LIMIT_PCT = 0.05          # дневной лимит экспозиции (доля банка)
WARN_SHARE = 0.8          # предупреждение «близко к лимиту» с 80% лимита


def _ou(side: str) -> str:
    s = (side or "").lower()
    if "over" in s:
        return "over"
    if "under" in s:
        return "under"
    return ""


def group_key(b: dict) -> tuple:
    return ((b.get("sport") or "").upper(), b.get("market") or "", _ou(b.get("side")))


def rho(a: dict, b: dict) -> float:
    ka, kb = group_key(a), group_key(b)
    if ka == kb:
        return RHO_SAME
    if ka[0] == kb[0]:
        return RHO_SAME_SPORT
    return RHO_CROSS


def effective(bets: List[dict]) -> float:
    """Эффективная экспозиция портфеля (в тех же долях, что stakes)."""
    s = [b["stake_pct"] for b in bets]
    var = sum(x * x for x in s)
    for i in range(len(s)):
        for j in range(i + 1, len(s)):
            var += 2 * rho(bets[i], bets[j]) * s[i] * s[j]
    return math.sqrt(max(0.0, var))


def _bank(db) -> Optional[float]:
    try:
        r = db.execute("SELECT v FROM settings WHERE k='bankroll'").fetchone()
        return float(json.loads(r["v"])["amount"]) if r else None
    except Exception:
        return None


def _limit(db) -> float:
    try:
        r = db.execute("SELECT v FROM settings WHERE k='exposure_limit'").fetchone()
        return float(r["v"]) if r else LIMIT_PCT
    except Exception:
        return LIMIT_PCT


def _bets(db, day: str, source: str) -> List[dict]:
    if source == "vbank":
        from . import vbank
        bank = vbank.state(db)["bank"] or 1.0
        try:
            rows = db.execute(
                "SELECT p.sport, p.grp, p.bet, c.stake "
                "FROM picks p JOIN coupons c ON c.id = p.coupon_id "
                "WHERE p.source IN ('bank','sandbox') AND substr(c.created_at,1,10)=?",
                (day,)).fetchall()
        except sqlite3.OperationalError:
            return []
        out = []
        for r in rows:
            t = (r["bet"] or "").lower()
            side = "over" if ("тб" in t or "итб" in t) else \
                "under" if ("тм" in t or "итм" in t) else ""
            out.append({"sport": r["sport"], "market": r["grp"] or "",
                        "side": side, "point": "",
                        "stake_pct": (r["stake"] or 0) / bank})
        return out
    try:
        rows = db.execute("SELECT sport, market, side, point, stake_pct, actual_result "
                          "FROM real_bets WHERE date=?", (day,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{"sport": r["sport"], "market": r["market"] or "", "side": r["side"] or "",
             "point": r["point"] or "", "stake_pct": r["stake_pct"] or 0.0,
             "result": r["actual_result"]} for r in rows]


def report(db, date: Optional[str] = None, source: str = "real",
           now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    day = date or now.astimezone(MSK).date().isoformat()
    bets = _bets(db, day, source)
    total = sum(b["stake_pct"] for b in bets)
    eff = effective(bets)
    limit = _limit(db)
    groups: dict = {}
    for b in bets:
        k = group_key(b)
        g = groups.setdefault(k, {"n": 0, "stake_pct": 0.0})
        g["n"] += 1
        g["stake_pct"] += b["stake_pct"]
    stopped = False
    try:
        from . import value_bets as vb
        stopped = vb._stopped_today(db, day)
    except Exception:
        pass
    return {"date": day, "source": source, "n": len(bets),
            "total_pct": total, "eff_pct": eff, "limit_pct": limit,
            "bank": _bank(db), "stopped": stopped,
            "warn": eff >= limit * WARN_SHARE, "exceeded": eff > limit,
            "groups": [{"sport": k[0], "market": k[1], "ou": k[2], **g}
                       for k, g in sorted(groups.items())]}


def render(rep: dict) -> str:
    pc = lambda x: f"{x * 100:.2f}%"
    lines = [f"🧮 ЭКСПОЗИЦИЯ ДНЯ {rep['date']} ({rep['source']}, ставок: {rep['n']})",
             f"Сумма ставок: {pc(rep['total_pct'])} банка · "
             f"эффективная (с корреляцией): {pc(rep['eff_pct'])} банка · "
             f"лимит: {pc(rep['limit_pct'])}"]
    if rep["bank"]:
        lines.append(f"В рублях: сумма {rep['total_pct'] * rep['bank']:,.0f}₽, "
                     f"эффективная {rep['eff_pct'] * rep['bank']:,.0f}₽ "
                     f"(банк {rep['bank']:,.0f}₽)".replace(",", " "))
    for g in rep["groups"]:
        ou = f" {g['ou']}" if g["ou"] else ""
        lines.append(f"  {g['sport']} {g['market']}{ou}: {g['n']} ставок, "
                     f"{pc(g['stake_pct'])} (rho={RHO_SAME:g} внутри группы)")
    if rep["exceeded"]:
        lines.append(f"⛔ ПРЕВЫШЕН дневной лимит {pc(rep['limit_pct'])} — "
                     "новые ставки сегодня не открывать")
    elif rep["warn"]:
        lines.append(f"⚠️ Близко к лимиту {pc(rep['limit_pct'])} — осторожно с новыми ставками")
    if rep["stopped"]:
        lines.append("⛔ СТОП: 2 луза подряд (value-контур) — день закрыт")
    if rep["n"] == 0:
        lines.append("Ставок за день нет — экспозиция 0.")
    return "\n".join(lines)


def badge(rep: dict) -> str:
    """Короткая строка для шапки дашборда/бота."""
    if not rep["n"]:
        return ""
    mark = " ⛔" if rep["exceeded"] else (" ⚠️" if rep["warn"] else "")
    return f"Экспозиция {rep['eff_pct'] * 100:.1f}% банка{mark}"
