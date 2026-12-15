"""Сигнал «Пари отстала»: линия (Pinnacle) сдвинулась между снимками, а цена
Пари на тот же исход не отреагировала — временный перевес в карточке.

Два прогона в день (10:30 и 21:00) дают пары снимков; сравниваем честную
вероятность и цену Пари по каждому исходу между соседними снимками. Сигнал:
сдвиг честного шанса ≥ MIN_SHIFT, цена Пари прежняя (±0.005), итоговый EV
по свежему шансу ≥ MIN_EV. Для карточек и дашборда — не автоставка.
"""

from __future__ import annotations

from typing import Dict, List, Optional

MIN_SHIFT = 0.02
MIN_EV = 0.005
PRICE_EPS = 0.005

TABLES = {"hockey": ("nhl_snapshots", "nhl_lines"),
          "basketball": ("nba_snapshots", "nba_lines")}


def _pairs(rows):
    """Соседние снимки одного исхода: (старый, новый)."""
    by: Dict[tuple, list] = {}
    for r in rows:
        by.setdefault((r["game_id"], r["market"], r["side"], r["point"]), []).append(r)
    for key in by:
        rs = sorted(by[key], key=lambda r: r["taken_at"])
        yield key, rs


def find(db_path: Optional[str] = None, sports=("hockey", "basketball")) -> List[dict]:
    from . import journal
    db = journal.connect(db_path or journal.DEFAULT_DB)
    out: List[dict] = []
    for sport in sports:
        s_t, l_t = TABLES[sport]
        rows = db.execute(
            f"SELECT l.game_id, l.market, l.side, l.point, l.fair, l.ru, "
            f"s.taken_at, s.start, s.home, s.away FROM {l_t} l "
            f"JOIN {s_t} s ON s.id = l.snapshot_id WHERE l.ru IS NOT NULL "
            f"ORDER BY l.game_id, l.market, l.side, l.point, s.taken_at").fetchall()
        if not rows:
            continue
        for (gid, market, side, point), rs in _pairs(rows):
            for old, new in zip(rs, rs[1:]):
                if old["taken_at"] == new["taken_at"]:
                    continue
                shift = new["fair"] - old["fair"]
                if abs(shift) < MIN_SHIFT:
                    continue
                if abs(new["ru"] - old["ru"]) > PRICE_EPS:
                    continue                     # Пари отреагировала — сигнала нет
                ev = new["fair"] * new["ru"] - 1
                if ev < MIN_EV:
                    continue
                out.append({"sport": sport, "home": new["home"], "away": new["away"],
                            "start": new["start"], "market": market, "side": side,
                            "point": point, "fair0": old["fair"], "fair1": new["fair"],
                            "price": new["ru"], "ev": ev, "taken_at": new["taken_at"]})
    out.sort(key=lambda s: -s["ev"])
    return out


def render(signals: List[dict]) -> str:
    if not signals:
        return "Сигналов «Пари отстала» нет — линия везде успела за Pinnacle."
    lines = ["⚡ Пари отстала (честный шанс сдвинулся, цена Пари прежняя):"]
    for s in signals[:10]:
        shift = s["fair1"] - s["fair0"]
        lines.append(f"  {s['home']} — {s['away']} [{s['sport']}]: {s['market']} {s['side']} {s['point']} "
                     f"{s['fair0']:.0%}→{s['fair1']:.0%} ({shift:+.0%}), Пари {s['price']:.2f} "
                     f"EV {s['ev'] * 100:+.1f}%")
    return "\n".join(lines)
