"""Профиль команды — три опоры оценки: сезон, тренд, ротация.

Не матчап, а состояние команды на дату матча:
  1. база актуального сезона (очки%, результативность, пропущенные);
  2. тренд последних N игр против базы (дельты со стрелкой ▲▬▼);
  3. ротация — ключа нет, профиль падает (в карточках: НБА сдвиг очков,
     НХЛ вратари/back-to-back, см. hockey_service/basketball_service).

Ветки (дома/гостях, фаворит/аутсайдер, мотивация) к профилю подключаются
в roles.py и context.py. В модель показатели не идут напрямую — только
после проверки walk-forward (дисциплина README): пока это разбор для
карточки и данные для обучения.

Считается из локальной истории (hist/), без сети.
"""

from __future__ import annotations

from typing import List, Optional

from .context import _score


def _collect(games, team: str, before_iso: str) -> List[tuple]:
    """[(start, gf, ga), ...] команды team до даты, от её лица."""
    rows = []
    for g in games:
        if g.start >= before_iso:
            continue
        s = _score(g)
        if not s:
            continue
        if team == g.home:
            rows.append((g.start, s[0], s[1]))
        elif team == g.away:
            rows.append((g.start, s[1], s[0]))
    rows.sort()
    return rows


def _metrics(rows, win_pts: int, draw_pts: int) -> dict:
    n = len(rows)
    gf = sum(r[1] for r in rows)
    ga = sum(r[2] for r in rows)
    pts = 0
    for _, f, c in rows:
        pts += win_pts if f > c else draw_pts if f == c else 0
    return {"n": n, "gf": gf / n, "ga": ga / n,
            "pts_pct": pts / (win_pts * n) if n else 0.0}


def team_profile(games, team: str, before_iso: str, win_pts: int = 2,
                 draw_pts: int = 1, trend_n: int = 7) -> Optional[dict]:
    """Сезон + тренд. None — истории меньше 3 матчей."""
    rows = _collect(games, team, before_iso)
    if len(rows) < 3:
        return None
    season = _metrics(rows, win_pts, draw_pts)
    trows = rows[-trend_n:]
    trend = _metrics(trows, win_pts, draw_pts)
    trend["delta_gf"] = trend["gf"] - season["gf"]
    trend["delta_pts"] = trend["pts_pct"] - season["pts_pct"]
    return {"season": season, "trend": trend, "n": len(rows)}


def _arrow(d: float, scale: float = 0.15) -> str:
    return "▲" if d > scale else "▼" if d < -scale else "▬"


def _short(name: str) -> str:
    return name.split()[-1] if " " in name else name


def profile_lines(games, home: str, away: str, before_iso: str,
                  win_pts: int = 2, draw_pts: int = 1,
                  trend_n: int = 7) -> List[str]:
    """Две строки профиля для карточки: сезон и тренд."""
    ph = team_profile(games, home, before_iso, win_pts, draw_pts, trend_n)
    pa = team_profile(games, away, before_iso, win_pts, draw_pts, trend_n)
    if not ph or not pa:
        return []
    sh, sa = ph["season"], pa["season"]
    th, ta = ph["trend"], pa["trend"]
    return [
        f"📊 сезон: {_short(home)} {sh['pts_pct']:.0%} · {sh['gf']:.1f}:{sh['ga']:.1f} "
        f"({sh['n']}) | {_short(away)} {sa['pts_pct']:.0%} · {sa['gf']:.1f}:{sa['ga']:.1f} ({sa['n']})",
        f"📈 тренд({th['n']}): {_short(home)} {th['pts_pct']:.0%} · {th['gf']:.1f}:{th['ga']:.1f} "
        f"{_arrow(th['delta_gf'])}{th['delta_gf']:+.1f} | {_short(away)} {ta['pts_pct']:.0%} · "
        f"{ta['gf']:.1f}:{ta['ga']:.1f} {_arrow(ta['delta_gf'])}{ta['delta_gf']:+.1f}",
    ]
