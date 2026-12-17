"""Прозрачность модели: входные данные + аудит (только чтение БД, 0 API).

«Входные данные»: источники линии/итогов по видам спорта, свежесть снимков,
объёмы данных, расписание снимков и кэш, какие фичи использует модель.
«Аудит модели»: reliability (заявленная вероятность vs факт по бакетам),
CLV-когорты real_bets, рекомендации auto_audit, значимые паттерны,
состояние адаптивной калибровки. Ничего не меняет и не ставит.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from typing import Optional

# какие фичи использует модель (описание для прозрачности, не расчёт)
FEATURES = {
    "hockey": "рейтинги по голам/броскам (NHL API), вратари (DailyFaceoff/NHL), "
              "B2B, травмы/star_out, rolling-окно по периодам (8 матчей)",
    "basketball": "рейтинги по очкам, составы/usage (травмы), B2B/rest, "
                  "звёзды out → тотал команды",
    "football": "история лиг (football-data.co.uk), ClubElo, форма/xG (understat), "
                "мотивация, составы",
}
LINE_SOURCE = "Pinnacle (The Odds API), честная вероятность — Shin devig"
PRICE_SOURCE = "Пари/Фонбет/Марафон — line-shopping (максимум цены)"
RESULTS_SOURCE = {"hockey": "NHL API (бесплатно)", "basketball": "ESPN (бесплатно)",
                  "football": "football-data.org / ESPN (бесплатно)"}
SCHEDULE = "фикс 19:00 МСК (все виды) + динамик каждый час при матчах через 1–3 ч"


def _count(db, table: str) -> int:
    try:
        return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def _last(db, table: str, col: str = "taken_at") -> Optional[str]:
    try:
        r = db.execute(f"SELECT MAX({col}) FROM {table}").fetchone()
        return r[0] if r else None
    except sqlite3.OperationalError:
        return None


def inputs(db) -> dict:
    """Входные данные модели: источники, свежесть, объёмы, расписание, кэш."""
    sports = []
    for sport, snap, lines, res in (
            ("hockey", "nhl_snapshots", "nhl_lines", "nhl_results"),
            ("basketball", "nba_snapshots", "nba_lines", "nba_results"),
            ("football", "snapshots", "edges", "results")):
        sports.append({"sport": sport, "snapshots": _count(db, snap),
                       "lines": _count(db, lines), "results": _count(db, res),
                       "last_snapshot": _last(db, snap),
                       "line_source": LINE_SOURCE, "price_source": PRICE_SOURCE,
                       "results_source": RESULTS_SOURCE[sport],
                       "features": FEATURES[sport]})
    return {"sports": sports,
            "extra_lines": _count(db, "extra_lines"),
            "extra_last": _last(db, "extra_lines"),
            "real_bets": _count(db, "real_bets"),
            "real_open": _count(db, "real_bets WHERE actual_result='open'")
            if _table_exists(db, "real_bets") else 0,
            "schedule": SCHEDULE,
            "cache_ttl_sec": os.environ.get("FOOTY_ODDS_CACHE_TTL", "1800"),
            "credits_policy": "The Odds API дёргают только агенты снимков и ручная "
                              "кнопка «Обновить линию»; веб/дашборд — только БД"}


def _table_exists(db, table: str) -> bool:
    try:
        db.execute(f"SELECT 1 FROM {table} LIMIT 1")
        return True
    except sqlite3.OperationalError:
        return False


BUCKETS = ((0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.01))


def reliability(db) -> list:
    """Заявленная вероятность vs фактический заход по бакетам (picks)."""
    try:
        rows = db.execute("SELECT prob, result FROM picks "
                          "WHERE result IN (0, 1) AND prob IS NOT NULL").fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for lo, hi in BUCKETS:
        rs = [r for r in rows if lo <= r["prob"] < hi]
        if not rs:
            continue
        stated = sum(r["prob"] for r in rs) / len(rs)
        actual = sum(1 for r in rs if r["result"] == 1) / len(rs)
        out.append({"bucket": f"{lo * 100:.0f}–{min(hi, 1.0) * 100:.0f}%",
                    "n": len(rs), "stated": stated, "actual": actual,
                    "delta_pp": (actual - stated) * 100,
                    "significant": len(rs) >= 30})
    return out


GATE_DELTA_PP = -3.0     # гейт: модель завышает p на ≥3 п.п. (значимо n≥30)
BADGE_DELTA_PP = 5.0     # бейдж: модель занижает p на >5 п.п. (значимо n≥30)
CLV_CONFIRM_N = 30       # гейт снимается только при подтверждённом CLV бакета


def bucket_label(p: float) -> Optional[str]:
    for lo, hi in BUCKETS:
        if lo <= p < hi:
            return f"{lo * 100:.0f}–{min(hi, 1.0) * 100:.0f}%"
    return None


def clv_by_bucket(db) -> dict:
    """CLV real_bets по бакетам заявленной вероятности (fair_prob)."""
    try:
        rows = db.execute("SELECT fair_prob, clv FROM real_bets "
                          "WHERE clv IS NOT NULL AND fair_prob IS NOT NULL").fetchall()
    except sqlite3.OperationalError:
        return {}
    acc: dict = {}
    for r in rows:
        lab = bucket_label(r["fair_prob"])
        if lab is None:
            continue
        a = acc.setdefault(lab, {"n": 0, "sum": 0.0})
        a["n"] += 1
        a["sum"] += r["clv"]
    return {k: {"n": v["n"], "mean": v["sum"] / v["n"]} for k, v in acc.items()}


def rules(db) -> list:
    """Гейт/бейдж по бакетам reliability — только отбор/отображение, НЕ
    множитель p в EV/стейке (защита от circular-калибровки, Platt/isotonic
    автоматически не включаются пока CLV real_bets n<30).

    gate: значимый бакет с Δ≤−3 п.п., ПОКА CLV real_bets в бакете не
    подтверждён (n≥30 и средний CLV>0). badge: значимый бакет с Δ>+5 п.п. —
    серая подсказка «кандидат на проверку реальными ставками», стейк не меняет."""
    clv = clv_by_bucket(db)
    out = []
    for b in reliability(db):
        c = clv.get(b["bucket"], {"n": 0, "mean": None})
        confirmed = c["n"] >= CLV_CONFIRM_N and (c["mean"] or 0) > 0
        gate = b["significant"] and b["delta_pp"] <= GATE_DELTA_PP and not confirmed
        badge = None
        if b["significant"] and b["delta_pp"] > BADGE_DELTA_PP:
            badge = (f"модель занижает ~{b['delta_pp']:+.0f} п.п. "
                     f"(песочница n={b['n']}) — кандидат на проверку "
                     f"реальными ставками")
        out.append({**b, "clv_n": c["n"], "clv_mean": c["mean"],
                    "confirmed": confirmed, "gate": gate, "badge": badge})
    return out


def gate_for(rules: list, p: float) -> Optional[dict]:
    lab = bucket_label(p)
    return next((r for r in rules if r["bucket"] == lab and r["gate"]), None)


def badge_for(rules: list, p: float) -> Optional[str]:
    lab = bucket_label(p)
    r = next((r for r in rules if r["bucket"] == lab), None)
    return r["badge"] if r else None


def audit(db, days: int = 30, now: Optional[datetime] = None) -> dict:
    from . import auto_audit, calibration, pattern_finder, real_bets as rb
    now = now or datetime.now(timezone.utc)
    rel = reliability(db)
    over = [b for b in rel if b["significant"] and b["delta_pp"] <= -3]
    try:
        clv = rb.clv_report(db, days=days, now=now)
    except Exception:
        clv = {"total": {"n": 0, "mean": None, "positive": None}, "cohorts": []}
    aa = auto_audit.audit(db, days=days, now=now)
    patterns = [p for p in pattern_finder.find(db, days=90, now=now)
                if p["significant"]]
    try:
        params = [dict(r) for r in db.execute(
            "SELECT sport, a, b, n, clv_mean, updated_at FROM calibration_params")]
    except sqlite3.OperationalError:
        params = []
    return {"reliability": rel, "overconfident_buckets": over,
            "rules": rules(db),
            "clv": clv, "auto_audit": aa, "patterns": patterns,
            "calibration_params": params,
            "calibrated": bool(params)}


def _db_path(db) -> Optional[str]:
    try:
        return db.execute("PRAGMA database_list").fetchone()[2]
    except Exception:
        return None


def render(rep: dict, inp: dict) -> str:
    lines = ["🔬 ВХОДНЫЕ ДАННЫЕ МОДЕЛИ"]
    for s in inp["sports"]:
        lines.append(f"  {s['sport']}: снимков {s['snapshots']}, строк линий "
                     f"{s['lines']}, итогов {s['results']} · последний снимок "
                     f"{(s['last_snapshot'] or '—')[:16]}")
        lines.append(f"    линия: {s['line_source']} · цена: {s['price_source']}")
        lines.append(f"    итоги: {s['results_source']} · фичи: {s['features']}")
    lines.append(f"  extra_lines: {inp['extra_lines']} · real_bets: {inp['real_bets']} "
                 f"(open {inp['real_open']})")
    lines.append(f"  расписание: {inp['schedule']} · кэш TTL {inp['cache_ttl_sec']} с")
    lines.append(f"  кредиты: {inp['credits_policy']}")
    lines += ["", "🧪 АУДИТ МОДЕЛИ"]
    if rep["reliability"]:
        lines.append("Reliability (заявлено vs факт, picks):")
        for b in rep["reliability"]:
            mark = "" if b["significant"] else " (мало данных)"
            lines.append(f"  {b['bucket']}: n={b['n']} · заявлено "
                         f"{b['stated'] * 100:.1f}% · факт {b['actual'] * 100:.1f}% · "
                         f"Δ {b['delta_pp']:+.1f} п.п.{mark}")
    else:
        lines.append("Reliability: рассчитанных советов с вероятностью пока нет.")
    if rep["overconfident_buckets"]:
        lines.append("⚠️ Overconfident-бакеты (n≥30, Δ≤−3 п.п.): " +
                     ", ".join(b["bucket"] for b in rep["overconfident_buckets"]))
    lines.append("Гейт/бейдж reliability (отбор/отображение, не коррекция p):")
    gb = [r for r in rep.get("rules", []) if r["gate"] or r["badge"]]
    if gb:
        for r in gb:
            if r["gate"]:
                lines.append(f"  ⛔ {r['bucket']}: ГЕЙТ — не для банка, пока CLV "
                             f"real_bets не подтверждён (clv n={r['clv_n']}, "
                             f"Δ{r['delta_pp']:+.1f} п.п., песочница n={r['n']})")
            if r["badge"]:
                lines.append(f"  ◽ {r['bucket']}: {r['badge']}")
    else:
        lines.append("  нет значимых перекосов (n≥30) — гейт/бейдж не активны.")
    lines.append("  p в EV/стейке не корректируется автоматически (Platt/isotonic "
                 "выключены, пока CLV реальных ставок n<30).")
    t = rep["clv"]["total"]
    lines.append(f"CLV real_bets: n={t['n']} · средний "
                 f"{(t['mean'] or 0) * 100:+.2f}% · положительных "
                 f"{(t['positive'] or 0) * 100:.0f}%")
    lines.append(rep["auto_audit"]["summary"])
    for r in rep["auto_audit"]["recommendations"]:
        lines.append(f"  • {r}")
    for p in rep["patterns"]:
        lines.append(f"  паттерн {p['cohort']}: {p['note']} (n={p['n']})")
    if rep["calibrated"]:
        for p in rep["calibration_params"]:
            lines.append(f"Калибровка {p['sport']}: a={p['a']:.3f} b={p['b']:+.3f} "
                         f"n={p['n']} ({p['updated_at']})")
    else:
        lines.append("Адаптивная калибровка: не применялась (мало рассчитанных "
                     "ставок или нет отрицательных CLV-когорт n≥30).")
    lines.append("Аудит — только чтение; рекомендации не автоставки.")
    return "\n".join(lines)
