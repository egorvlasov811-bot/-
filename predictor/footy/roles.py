"""Ролевые метки: слот «команда × площадка × роль (фаворит/аутсайдер)».

Гипотеза (проверена на закрывающих линиях NBA 2023–26, roles_config.json):
роль важнее формы — одна и та же команда в разных слотах ведёт себя как
разные клубы. Золотые слоты (заход заметно выше обещанного) усиливают оценку,
анти-слоты режут и в карточке помечаются флагом.

Источники меток:
  * roles_config.json — статика: NBA из закрытий ESPN BET/DraftKings (n≥30),
    NHL — матрица из журнала пользователя (n пока не заполнены);
  * learn_roles(picks-db) — самообучение: те же слоты считаются по архиву
    рассчитанных советов (source footy/paper/bank), сглаживание как в vbank.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Dict, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "..", "roles_config.json")
PRIOR = 15.0
K_LO, K_HI = 0.75, 1.25        # пределы ролевой поправки
LEARN_MIN_N = 15               # меньше — не учимся

_cache: Optional[dict] = None


def load(path: Optional[str] = None) -> dict:
    global _cache
    if _cache is None:
        with open(path or os.environ.get("FOOTY_ROLES", DEFAULT_CONFIG),
                  encoding="utf-8") as f:
            _cache = json.load(f)
    return _cache


def reset_cache() -> None:
    global _cache
    _cache = None


def slot_of(home: str, away: str, team: str, p: float) -> Tuple[str, str]:
    """(площадка, роль) для команды ставки: venue — где играет, роль — по шансу."""
    venue = "home" if team == home else "away"
    return venue, "fav" if p >= 0.5 else "dog"


def role_mark(sport: str, team: str, venue: str, role: str,
              cfg: Optional[dict] = None) -> Optional[dict]:
    """Метка слота из конфига: golden / anti / None (нет данных)."""
    cfg = cfg or load()
    meta = cfg.get("meta", {})
    s = (cfg.get(sport) or {}).get(team, {}).get(f"{venue}_{role}")
    if not s:
        return None
    hit, n = s.get("hit", 0.0), s.get("n", 0)
    if n == 0:                       # ручные метки (журнал пользователя): без порога n
        cls = "golden" if hit >= meta.get("golden_min_hit", 0.78) else \
              "anti" if hit <= meta.get("anti_max_hit", 0.25) else None
        return {"cls": cls, "hit": hit, "n": n} if cls else None
    if hit >= meta.get("golden_min_hit", 0.78) and n >= meta.get("golden_min_n", 50):
        return {"cls": "golden", "hit": hit, "n": n}
    if hit <= meta.get("anti_max_hit", 0.25) and n >= meta.get("anti_min_n", 40):
        return {"cls": "anti", "hit": hit, "n": n}
    return None


def learn_roles(db: sqlite3.Connection) -> Dict[tuple, dict]:
    """{(спорт, команда, площадка, роль): {n, won, exp, k}} из архива picks.

    k = (зашло + PRIOR) / (обещано + PRIOR) — как в vbank.learn, но по слотам.
    Команда ставки — та, чьё имя есть в тексте (полные названия из карточек)."""
    rows = db.execute("SELECT sport, home, away, bet, prob, result FROM picks "
                      "WHERE source IN ('footy','paper','bank') AND prob IS NOT NULL "
                      "AND result IN (0, 1) AND sport IN ('hockey','basketball')"
                      ).fetchall()
    out: Dict[tuple, dict] = {}
    for r in rows:
        team = r["home"] if r["home"] and r["home"] in (r["bet"] or "") else \
               r["away"] if r["away"] and r["away"] in (r["bet"] or "") else None
        if not team:
            continue
        venue, role = slot_of(r["home"], r["away"], team, r["prob"])
        s = out.setdefault((r["sport"], team, venue, role),
                           {"n": 0, "won": 0.0, "exp": 0.0})
        s["n"] += 1
        s["won"] += r["result"]
        s["exp"] += r["prob"]
    for s in out.values():
        s["k"] = (s["won"] + PRIOR) / (s["exp"] + PRIOR)
    return out


def adjust_prob(p: float, sport: str, home: str, away: str, team: str,
                learned: Optional[Dict[tuple, dict]] = None) -> Tuple[float, Optional[dict]]:
    """Ролевая поправка шанса. Возвращает (p_new, mark): mark — метка слота
    (для флага в карточке) или None."""
    venue, role = slot_of(home, away, team, p)
    mark = role_mark(sport, team, venue, role)
    k = None
    if learned:
        s = learned.get((sport, team, venue, role))
        if s and s["n"] >= LEARN_MIN_N:
            k = s["k"]
    if mark and k is None:
        # статическая метка: k по её же доле (сглажено)
        k = (mark["hit"] * max(mark["n"], PRIOR) + PRIOR) / (p * max(mark["n"], PRIOR) + PRIOR) \
            if mark["n"] else (1.0 + (mark["hit"] - p))
    if k is None:
        return p, mark
    k = min(max(k, K_LO), K_HI)
    return min(0.97, p * k), mark


def apply_to_view(v, sport: str, home: str, away: str) -> None:
    """Метки слота в карточке: анти-роль снимает ставку с совета, золотая —
    помечается предупреждением (в сумме/уверенность не лезет)."""
    for b, c in list(v.picks):
        side = b.key[1] if b.key and len(b.key) > 1 and b.key[1] in ("home", "away") else None
        if side is None:
            continue
        team = home if side == "home" else away
        _, mark = adjust_prob(b.prob, sport, home, away, team)
        if not mark:
            continue
        slot_ru = "фаворит" if b.prob >= 0.5 else "аутсайдер"
        venue_ru = "дома" if side == "home" else "в гостях"
        if mark["cls"] == "anti":
            v.picks.remove((b, c))
            v.warnings.append(f"анти-роль: {team} {venue_ru} {slot_ru} — слот заходил "
                              f"в {mark['hit']:.0%} — снимаю с совета")
        else:
            v.warnings.append(f"золотая роль: {team} {venue_ru} {slot_ru} — "
                              f"слот заходит в {mark['hit']:.0%}")
