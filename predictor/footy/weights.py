"""Веса «оценки footy» (линия / модель / Elo) — подбираются по журналу.

Журнал (journal.snapshots + results) хранит для сыгранных матчей 1X2 по
честной линии Pinnacle, модели и Elo на момент первого снимка. Подбираем
веса смеси p = w_line·линия + w_model·модель + w_elo·Elo по минимуму
log-loss, затем стягиваем к исходным PRIOR: доля данных = n / (n + SHRINK_N),
— на 60 матчах веса почти не двигаются, к 300+ определяются данными.
Пересчёт — каждое утро в дайджесте (бесплатно), файл hist/weights.json.
"""

from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from typing import Dict, List, Optional

from .data import history

PRIOR = {"line": 0.8, "model": 0.1, "elo": 0.1}
SHRINK_N = 300.0
PATH = os.path.join(history.DEFAULT_DIR, "weights.json")
STEP = 0.05


def _rows(db) -> List[dict]:
    rows = db.execute(
        "SELECT s.f_home, s.f_draw, s.f_away, s.m_home, s.m_draw, s.m_away, "
        "s.e_home, s.e_draw, s.e_away, r.hg, r.ag FROM snapshots s JOIN results r "
        "USING (fixture_id) WHERE r.hg IS NOT NULL AND s.f_home IS NOT NULL AND s.id = "
        "(SELECT MIN(id) FROM snapshots s2 WHERE s2.fixture_id = s.fixture_id)").fetchall()
    out = []
    for r in rows:
        o = "home" if r["hg"] > r["ag"] else "draw" if r["hg"] == r["ag"] else "away"
        g = lambda p: {k: r[f"{p}_{k}"] for k in ("home", "draw", "away")}
        e = g("e") if r["e_home"] is not None else None
        out.append({"o": o, "line": g("f"), "model": g("m"), "elo": e})
    return out


def _mix(r: dict, w: Dict[str, float]) -> float:
    parts = [(k, w[k]) for k in ("line", "model", "elo") if r.get(k) and w.get(k, 0) > 0]
    tot = sum(v for _, v in parts) or 1.0
    return sum(r[k][r["o"]] * v for k, v in parts) / tot


def logloss(rows: List[dict], w: Dict[str, float]) -> Optional[float]:
    if not rows:
        return None
    return sum(-math.log(max(_mix(r, w), 1e-9)) for r in rows) / len(rows)


def fit(db) -> dict:
    rows = _rows(db)
    n = len(rows)
    out = {"n": n, "prior": PRIOR, "ll_prior": logloss(rows, PRIOR),
           "ll_line": logloss(rows, {"line": 1.0})}
    if n < 20:
        out.update(fitted=PRIOR, weights=PRIOR, ll_fit=out["ll_prior"])
        return out
    best, best_ll = PRIOR, out["ll_prior"]
    steps = int(round(1 / STEP))
    for i in range(steps + 1):
        for j in range(steps + 1 - i):
            w = {"model": i * STEP, "elo": j * STEP}
            w["line"] = 1 - w["model"] - w["elo"]
            ll = logloss(rows, w)
            if ll < best_ll - 1e-12:
                best, best_ll = w, ll
    a = n / (n + SHRINK_N)
    eff = {k: round((1 - a) * PRIOR[k] + a * best[k], 3) for k in PRIOR}
    out.update(fitted={k: round(v, 3) for k, v in best.items()}, ll_fit=best_ll,
               weights=eff, ll_eff=logloss(rows, eff), share=round(a, 3))
    return out


def save(db, path: str = PATH) -> dict:
    res = fit(db)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    current.cache_clear()
    return res


@lru_cache(maxsize=1)
def current(path: str = PATH) -> Dict[str, float]:
    try:
        with open(path, encoding="utf-8") as f:
            w = json.load(f)["weights"]
        return {k: float(w[k]) for k in PRIOR}
    except Exception:
        return dict(PRIOR)


def render(res: dict) -> str:
    f = lambda x: "—" if x is None else f"{x:.4f}"
    w = res["weights"]
    lines = [f"Веса оценки footy по журналу ({res['n']} матчей):",
             f"  сейчас: линия {w['line']:.2f} · модель {w['model']:.2f} · Elo {w['elo']:.2f}",
             f"  log-loss: только линия {f(res['ll_line'])}, исходные 0.8/0.1/0.1 {f(res['ll_prior'])}"]
    if res.get("fitted") and res["n"] >= 20:
        b = res["fitted"]
        lines.append(f"  лучшие на истории: линия {b['line']:.2f} · модель {b['model']:.2f} · "
                     f"Elo {b['elo']:.2f} ({f(res['ll_fit'])}); доля данных {res['share'] * 100:.0f}%")
    return "\n".join(lines)
