"""Стоп-фильтры периодных ног по эмпирике внешней модели (спека 21.12).

Аудит на наших данных (nhl_results + nhl_snapshots, 36 матчей с периодными
голами, read-only): P3 home-фаворит ведёт в 1 шайбу после P2 → ИТБ 0.5
фаворита в P3: n=7, 3 зашло (43% — совпало с внешними 43%, но n<30);
P2 фаворит ведёт в 2+ после P1 → ИТБ 0.5 фаворита в P2: n=6, 6 зашло
(100% — направление ПРОТИВОПОЛОЖНО внешним 61%, n<30). Камбэк-победа
фаворита в лайве и «фаворит 1.81+ в гору» непроверяемы: лайв-логов и
лайв-кэфов в БД нет.

По спеке: n<30 → «недостаточно данных», ГЕЙТ НЕ внедряется — функция
используется только для ⛔-пометки в payload preliminary (отображение).
Гейт включится (gate_enabled) только когда когорта наберёт n≥30 и
winrate<50%. Основные рынки (regsp/regtot/ml/…) не трогаются."""

from __future__ import annotations

import sqlite3
from typing import Optional

P3_REASON = "P3: фаворит ведёт в 1 шайбу дома → ИТБ 0.5 43% (n=23)"
P2_REASON = "P2: ведение в 2+ → расслабление 61%"
MIN_N = 30
MAX_WR = 0.50


def _itb05(pick: dict, period: int, team: int) -> bool:
    return (pick.get("market") == f"team_totals_p{period}"
            and pick.get("side") == f"team{team}_over"
            and str(pick.get("point") or "") == "0.5")


def period_stop_reason(pick: dict, score_state) -> Optional[str]:
    """Причина стопа для периодной ноги или None. score_state =
    (period, home_score, away_score, is_home_favorite) — лайв-состояние;
    None (прематч) → стопа нет."""
    if score_state is None:
        return None
    period, hg, ag, fav_home = score_state
    diff = hg - ag
    if period == 3 and fav_home and diff == 1 and _itb05(pick, 3, 1):
        return P3_REASON
    if period == 2 and _itb05(pick, 2, 1 if fav_home else 2):
        if (fav_home and diff >= 2) or (not fav_home and diff <= -2):
            return P2_REASON
    return None


def check_period_stop_filters(pick: dict, score_state) -> bool:
    """True = нога проходит (стопа нет). Только периодные ИТБ 0.5 фаворита;
    основные рынки всегда True."""
    return period_stop_reason(pick, score_state) is None


def audit_period_stops(db: sqlite3.Connection) -> dict:
    """Когорты стоп-фильтров на наших данных: n/won/winrate по периодным
    голам nhl_results (дедуп снимков MAX(id)); фаворит — по fair/model p
    хозяев >0.5. Read-only, 0 API."""
    try:
        rows = db.execute(
            "SELECT s.m_home, s.f_home, r.hp1, r.ap1, r.hp2, r.ap2, r.hp3, r.ap3 "
            "FROM nhl_results r JOIN (SELECT game_id, MAX(id) mid FROM nhl_snapshots "
            "GROUP BY game_id) x ON x.game_id = r.game_id "
            "JOIN nhl_snapshots s ON s.id = x.mid "
            "WHERE r.hp1 IS NOT NULL AND r.ap1 IS NOT NULL AND r.hp2 IS NOT NULL "
            "AND r.ap2 IS NOT NULL AND r.hp3 IS NOT NULL AND r.ap3 IS NOT NULL"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    p3n = p3w = p2n = p2w = 0
    for r in rows:
        fav_home = (r["f_home"] or r["m_home"] or 0.5) > 0.5
        d1 = r["hp1"] - r["ap1"]
        d2 = (r["hp1"] + r["hp2"]) - (r["ap1"] + r["ap2"])
        if fav_home and d2 == 1:
            p3n += 1
            p3w += int(r["hp3"] >= 1)
        if (fav_home and d1 >= 2) or (not fav_home and d1 <= -2):
            p2n += 1
            p2w += int((r["hp2"] if fav_home else r["ap2"]) >= 1)
    return {
        "p3_home_lead1": {"n": p3n, "won": p3w,
                          "winrate": p3w / p3n if p3n else None},
        "p2_lead2": {"n": p2n, "won": p2w,
                     "winrate": p2w / p2n if p2n else None},
    }


def gate_enabled(audit: dict) -> bool:
    """Гейт только при подтверждённой эмпирике: n≥30 и winrate<50%."""
    return any(c["n"] >= MIN_N and c["winrate"] is not None
               and c["winrate"] < MAX_WR for c in audit.values())
