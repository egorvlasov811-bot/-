"""Валидация shadow-фич НА ВСЕХ ИСХОДАХ снятых матчей (не на отобранных picks).

0 запросов к API: модельные p берутся из снимков (m_home / m_over55), факты —
из nhl_results; фичи — из nhl_team_form/nhl_injuries на момент снимка.
«Модель БЕЗ фичи» = сохранённая модельная p как есть; «С фичей» = логистическая
поправка logit(p) + c·x (градиентный спуск, чистый python). Фича считается
валидированной только если Brier снижается на всех исходах (порог 0.001) при
n≥30; иначе остаётся shadow. Подгонка с фичей — 2-fold cross-fit (обучение на
половине, оценка на другой), чтобы шумовая фича не «улучшала» Brier overfit'ом.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import List, Optional

MIN_N = 30
MIN_BRIER_GAIN = 0.001
FEATURES = ("pdo_diff", "pdo10_diff", "shots_diff", "shots5_diff",
            "travel_away", "gsax_diff", "star_out_diff", "b2b_diff")


def _dt(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _logit(p: float) -> float:
    p = min(0.999, max(0.001, p))
    return math.log(p / (1 - p))


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


def dataset(db, sport: str = "nhl") -> List[dict]:
    """Все исходы снятых матчей с модельной p и shadow-фичами на момент снимка."""
    from . import team_form
    if sport != "nhl":
        return []
    try:
        snaps = db.execute(
            "SELECT s.id, s.taken_at, s.home, s.away, s.m_home, s.m_over55, "
            "r.hg, r.ag FROM nhl_snapshots s JOIN nhl_results r "
            "ON r.game_id = s.game_id WHERE s.id IN "
            "(SELECT MAX(id) FROM nhl_snapshots GROUP BY game_id)").fetchall()
    except Exception:
        return []
    rows = []
    for s in snaps:
        now = _dt(s["taken_at"])
        fh = team_form.latest(db, s["home"], now) or {}
        fa = team_form.latest(db, s["away"], now) or {}

        def diff(k):
            a, b = fh.get(k), fa.get(k)
            return a - b if a is not None and b is not None else None

        def stars(team):
            r = db.execute("SELECT COUNT(*) c FROM nhl_injuries WHERE team=? "
                           "AND status IN ('out','ir') AND is_star=1 "
                           "AND (taken_at IS NULL OR taken_at<=?)",
                           (team, s["taken_at"])).fetchone()
            return r["c"] if r else 0

        feats = {"pdo_diff": diff("pdo"), "pdo10_diff": diff("last10_pdo"),
                 "shots_diff": diff("shots_for"), "shots5_diff": diff("last5_shots"),
                 "travel_away": fa.get("travel_km"), "gsax_diff": diff("gsax60"),
                 "star_out_diff": stars(s["home"]) - stars(s["away"]),
                 "b2b_diff": diff("b2b_flag")}
        hg, ag = s["hg"], s["ag"]
        if s["m_home"] is not None:
            rows.append({"p": s["m_home"], "y": int(hg > ag), "feats": feats})
        if s["m_over55"] is not None and hg + ag != 5.5:
            rows.append({"p": s["m_over55"], "y": int(hg + ag > 5.5),
                         "feats": feats})
    return rows


def _fit(rows: List[dict], feat: Optional[str]) -> List[float]:
    """Логистическая регрессия [1, logit(p)] (+ x стандартизованный)."""
    xs = [[1.0, _logit(r["p"])] for r in rows]
    if feat:
        vals = [r["feats"][feat] for r in rows]
        mu = sum(vals) / len(vals)
        sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals)) or 1.0
        for x, v in zip(xs, vals):
            x.append((v - mu) / sd)
    k = len(xs[0])
    th = [0.0] * k
    th[0], th[1] = 0.0, 1.0
    n = len(rows)
    for _ in range(400):
        grad = [0.0] * k
        for x, r in zip(xs, rows):
            e = _sig(sum(t * v for t, v in zip(th, x))) - r["y"]
            for j in range(k):
                grad[j] += e * x[j]
        for j in range(k):
            th[j] -= 0.05 * grad[j] / n
    return th


def _ps(rows: List[dict], th: List[float], feat: str, mu: float,
        sd: float) -> List[float]:
    ps = []
    for r in rows:
        x = [1.0, _logit(r["p"]), (r["feats"][feat] - mu) / sd]
        ps.append(_sig(sum(t * v for t, v in zip(th, x))))
    return ps


def _brier_ll(ps: List[float], rows: List[dict]) -> tuple:
    brier = sum((p - r["y"]) ** 2 for p, r in zip(ps, rows)) / len(rows)
    ll = -sum(r["y"] * math.log(min(0.999, max(0.001, p))) +
              (1 - r["y"]) * math.log(min(0.999, max(0.001, 1 - p)))
              for p, r in zip(ps, rows)) / len(rows)
    return brier, ll


def _crossfit_ps(rows: List[dict], feat: str) -> List[float]:
    """2-fold cross-fit: обучение на одной половине, предсказание на другой —
    защита от in-sample overfit (шумовая фича не должна «улучшать» Brier)."""
    ps = [0.0] * len(rows)
    for fold in (0, 1):
        train = rows[fold::2]
        test_idx = list(range(1 - fold, len(rows), 2))
        vals = [r["feats"][feat] for r in train]
        mu = sum(vals) / len(vals)
        sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals)) or 1.0
        th = _fit(train, feat)
        for j, p in zip(test_idx, _ps([rows[i] for i in test_idx], th, feat, mu, sd)):
            ps[j] = p
    return ps


def validate(db, sport: str = "nhl") -> List[dict]:
    rows = dataset(db, sport)
    out = []
    for feat in FEATURES:
        rs = [r for r in rows if r["feats"].get(feat) is not None]
        if len(rs) < MIN_N:
            out.append({"feature": feat, "n": len(rs), "brier_without": None,
                        "brier_with": None, "delta": None,
                        "logloss_without": None, "logloss_with": None,
                        "verdict": f"недостаточно данных (n={len(rs)})"})
            continue
        bw, lw = _brier_ll([r["p"] for r in rs], rs)   # модель как есть, без фичи
        bf, lf = _brier_ll(_crossfit_ps(rs, feat), rs)
        ready = bf <= bw - MIN_BRIER_GAIN
        out.append({"feature": feat, "n": len(rs), "brier_without": bw,
                    "brier_with": bf, "delta": bf - bw,
                    "logloss_without": lw, "logloss_with": lf,
                    "verdict": "валидировано, готово к вводу в EV" if ready
                    else "shadow (Brier не снижается)"})
    return out


def render(res: List[dict]) -> str:
    lines = ["🧪 ВАЛИДАЦИЯ SHADOW-ФИЧ НА ВСЕХ ИСХОДАХ (не picks):",
             "фича | n | Brier без | Brier с | Δ | вердикт"]
    for r in res:
        if r["brier_without"] is None:
            lines.append(f"{r['feature']} | {r['n']} | — | — | — | {r['verdict']}")
        else:
            lines.append(f"{r['feature']} | {r['n']} | {r['brier_without']:.4f} | "
                         f"{r['brier_with']:.4f} | {r['delta']:+.4f} | {r['verdict']}")
    lines.append("Валидировано = Brier снизился на всех исходах (≥0.001, n≥30); "
                 "ввод в EV — отдельным решением после CLV реальных ставок.")
    return "\n".join(lines)
