"""Настройки модели по лиге: полураспад формы, псевдо-игры, rho Диксона–Коулза.

Подбор — walk-forward на СТАРЫХ сезонах лиги (прогноз на матч только по
матчам до него), метрика — log-loss 1X2. Проверка — на последних двух
сезонах, которых подбор не видел: настройки лиги включаются, только если там
они точнее общих (DEFAULT) хотя бы на MIN_GAIN. Иначе выбор лучшего из 48
вариантов на тех же матчах — подгонка под шум.
Файл hist/league_params.json; `footy tune` пересчитывает (бесплатно, ~минута).
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

from .data import history

DEFAULT = (365.0, 5.0, -0.08)          # полураспад, псевдо-игры, rho — как было
HL_GRID = (180.0, 365.0, 540.0, 730.0)
PG_GRID = (2.0, 5.0, 10.0)
RHO_GRID = (-0.12, -0.08, -0.04, 0.0)
MIN_GAIN = 0.002                        # log-loss: меньше — не трогаем
SEASONS = 4
PATH = os.path.join(history.DEFAULT_DIR, "league_params.json")


def _csvs() -> List[str]:
    out = []
    for lg in list(history.LEAGUES.values()) + list(history.EXTRA.values()):
        if lg.csv and lg.csv not in out:
            out.append(lg.csv)
    return out


def _ll(ms, hl, pg, rho) -> Tuple[float, int]:
    from . import calibrate as cal
    p = cal.grid_search_ratings(ms, half_life_grid=(hl,), prior_games_grid=(pg,),
                                rho_grid=(rho,))[0]
    return p.log_loss, p.n


def tune_league(csv: str, directory: str = history.DEFAULT_DIR) -> Optional[dict]:
    """Подбор на старых сезонах, проверка на последних двух (прошлый + текущий),
    которых подбор не видел. Прогноз walk-forward детерминирован, поэтому
    log-loss проверочных матчей = разность прогонов «все сезоны» и «старые»."""
    from . import backtest as bt
    from . import calibrate as cal
    files = history.local_files(csv, directory)[-SEASONS:]
    if len(files) < 3:
        return None
    old, full = bt.load_history(files[:-2]), bt.load_history(files)
    if len(old) < 300 or len(full) - len(old) < 150:
        return None
    pts = [p for p in cal.grid_search_ratings(old, half_life_grid=HL_GRID, prior_games_grid=PG_GRID,
                                              rho_grid=RHO_GRID) if p.n > 0]
    if not pts:
        return None
    best = (pts[0].half_life_days, pts[0].prior_games, pts[0].rho)

    def holdout(cfg):
        lf, nf = _ll(full, *cfg)
        lo, no = _ll(old, *cfg)
        return (lf * nf - lo * no) / (nf - no), nf - no
    b_ll, n = holdout(best)
    d_ll, _ = holdout(DEFAULT) if best != DEFAULT else (b_ll, n)
    gain = d_ll - b_ll
    return {"csv": csv, "n": n, "default_ll": round(d_ll, 5), "best": list(best),
            "best_ll": round(b_ll, 5), "gain": round(gain, 5), "use": gain >= MIN_GAIN,
            "fit_on": len(old)}


def tune_all(directory: str = history.DEFAULT_DIR, path: str = PATH) -> Dict[str, dict]:
    out = {}
    for csv in _csvs():
        try:
            r = tune_league(csv, directory)
        except Exception as e:
            print(f"{csv}: {e}")
            continue
        if r:
            out[csv] = r
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    params.cache_clear()
    return out


@lru_cache(maxsize=1)
def _load(path: str = PATH) -> Dict[str, dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def params(code: str, path: str = PATH) -> Tuple[float, float, float]:
    """(полураспад, псевдо-игры, rho) для лиги (код турнира или CSV)."""
    if not os.environ.get("FOOTY_LEAGUE_PARAMS", "1"):
        return DEFAULT
    try:
        csv = history.league(code).csv or code
    except Exception:
        csv = code
    r = _load(path).get(csv)
    return tuple(r["best"]) if r and r.get("use") else DEFAULT


params.cache_clear = _load.cache_clear   # type: ignore[attr-defined]


def render(res: Dict[str, dict]) -> str:
    lines = ["Настройки модели по лигам (walk-forward, log-loss 1X2; меньше — точнее):"]
    for csv, r in sorted(res.items()):
        hl, pg, rho = r["best"]
        mark = "✅ включено" if r["use"] else "— общие"
        lines.append(f"  {csv:4} проверка на {r['n']:4} новых матчах: общие {r['default_ll']:.4f}, "
                     f"подобранные {r['best_ll']:.4f} ({r['gain']:+.4f}; полураспад {hl:g} д, "
                     f"псевдо-игр {pg:g}, rho {rho:g}) {mark}")
    return "\n".join(lines)
