"""Факторы состава/усталости НХЛ перед сверкой с линией и расчётом EV.

  * star_out — топ-1 бомбардир команды вне игры (nhl_injuries: ручной флаг
    --star или совпадение с топ-бомбардиром из кэша club-stats NHL API):
    модельная вероятность победы ×0.90 (−10%, ТЗ 8–12%) + SKIP-предупреждение;
  * goalie — стартовый вратарь PROJECTED (не подтверждён, возможен бэкап):
    ×0.94 (−6%, ТЗ 5–7%);
  * b2b — команда играла накануне: ×0.96 (−4%, ТЗ 3–5%).

Поправки применяются ТОЛЬКО к мнению модели (v.model["ml_home"]) до сверки
с линией: линия Pinnacle уже учитывает составы/усталость, поэтому двойной
счёт в честной линии не делаем — заниженная модель отсекает советы против
линии (us_ru.repick: модель не должна быть ниже линии больше чем на slack).
Кандидаты банка (padj от линии) не меняются. Отключить: FOOTY_HOCKEY_FACTORS=0.
"""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Optional

STAR_OUT_MULT = 0.90
GOALIE_MULT = 0.94
B2B_MULT = 0.96
SCORER_CACHE_DAYS = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS nhl_injuries (
  team TEXT NOT NULL, player TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'out',
  is_star INTEGER NOT NULL DEFAULT 0, updated_at TEXT,
  PRIMARY KEY (team, player)
);
CREATE TABLE IF NOT EXISTS nhl_top_scorers (
  team TEXT PRIMARY KEY, player TEXT, goals INTEGER, season TEXT, updated_at TEXT
);
"""


def connect(db=None):
    from . import vbank
    if db is None or isinstance(db, str):
        db = vbank.connect(db)
    db.executescript(SCHEMA)
    # миграция: колонки автопарсера (injury_report.fill) для уже созданных БД
    have = {r[1] for r in db.execute("PRAGMA table_info(nhl_injuries)")}
    for col, decl in (("game_id", "INTEGER"), ("source", "TEXT"), ("taken_at", "TEXT")):
        if col not in have:
            db.execute(f"ALTER TABLE nhl_injuries ADD COLUMN {col} {decl}")
    return db


def _now(now: Optional[datetime] = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _season(now: datetime) -> str:
    y = now.year if now.month >= 9 else now.year - 1
    return f"{y}{y + 1}"


def add_injury(db, team: str, player: str, status: str = "out",
               star: bool = False, now: Optional[datetime] = None) -> None:
    db = connect(db)
    db.execute("INSERT OR REPLACE INTO nhl_injuries (team, player, status, is_star, "
               "updated_at, source) VALUES (?,?,?,?,?,?)",
               (team, player, status, int(star), _now(now).isoformat(timespec="seconds"),
                "manual"))
    db.commit()


def top_scorer(db, team: str, abbr: Optional[str] = None,
               now: Optional[datetime] = None) -> Optional[str]:
    """Топ-1 бомбардир команды: кэш nhl_top_scorers (7 дней), при промахе —
    бесплатный NHL club-stats API. None — неизвестен (фактор не применяем)."""
    db.executescript(SCHEMA)
    now = _now(now)
    row = db.execute("SELECT player, updated_at FROM nhl_top_scorers WHERE team=?",
                     (team,)).fetchone()
    if row and row["player"]:
        try:
            ts = datetime.fromisoformat(row["updated_at"])
            if now - ts < timedelta(days=SCORER_CACHE_DAYS):
                return row["player"]
        except (TypeError, ValueError):
            pass
    if not abbr:
        return row["player"] if row else None
    try:
        url = f"https://api-web.nhle.com/v1/club-stats/{abbr}/{_season(now)}/2"
        # NHL отдаёт 403 на дефолтный User-Agent urllib — нужен браузерный
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 footy"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.load(r)
        best, goals = None, -1
        for s in data.get("skaters", []):
            g = s.get("goals", 0)
            if g > goals:
                name = s.get("skaterFullName") or \
                    f"{(s.get('firstName') or {}).get('default', '')} " \
                    f"{(s.get('lastName') or {}).get('default', '')}".strip()
                best, goals = name, g
        if best:
            db.execute("INSERT OR REPLACE INTO nhl_top_scorers (team, player, goals, "
                       "season, updated_at) VALUES (?,?,?,?,?)",
                       (team, best, goals, _season(now), now.isoformat(timespec="seconds")))
            db.commit()
        return best
    except Exception:
        return row["player"] if row else None


def star_out(db, team: str, abbr: Optional[str] = None,
             now: Optional[datetime] = None) -> Optional[str]:
    """Имя выбывшего топ-бомбардира (ручной флаг --star или совпадение с
    топ-1 по голам), иначе None. Авто-строки (source='auto') игнорируются:
    shadow до валидации CLV — в модель не входят, только гейт-пометка и UI."""
    db = connect(db)
    rows = db.execute("SELECT player, is_star FROM nhl_injuries WHERE team=? "
                      "AND status IN ('out','ir') "
                      "AND (source IS NULL OR source='manual')", (team,)).fetchall()
    for r in rows:
        if r["is_star"]:
            return r["player"]
    if not rows:
        return None
    ts = top_scorer(db, team, abbr, now)
    if not ts:
        return None
    for r in rows:
        if r["player"].lower() == ts.lower():
            return r["player"]
    return None


def factors(v, db=None, now: Optional[datetime] = None) -> dict:
    """Мультипликаторы модельной вероятности победы по сторонам + причины."""
    db = connect(db)
    g = v.game
    mult = {"home": 1.0, "away": 1.0}
    notes, skip = [], False
    gl = getattr(v, "goalies", None) or (None, None)
    b2b = getattr(v, "b2b", (False, False))
    for i, (side, team, abbr) in enumerate((
            ("home", g.home, getattr(g, "home_abbr", None)),
            ("away", g.away, getattr(g, "away_abbr", None)))):
        out = star_out(db, team, abbr, now)
        if out:
            mult[side] *= STAR_OUT_MULT
            notes.append(f"⭐ {team}: топ-бомбардир {out} вне игры — "
                         f"−{round((1 - STAR_OUT_MULT) * 100)}% к победе (модель)")
            skip = True
        gk = gl[i] if i < len(gl) else None
        if gk is not None and gk.status == "projected":
            mult[side] *= GOALIE_MULT
            notes.append(f"🥅 {team}: вратарь {gk.name} PROJECTED (возможен бэкап) — "
                         f"−{round((1 - GOALIE_MULT) * 100)}% (модель)")
        if b2b[i]:
            mult[side] *= B2B_MULT
            notes.append(f"😮‍💨 {team}: играла вчера (b2b) — "
                         f"−{round((1 - B2B_MULT) * 100)}% (модель)")
    return {"mult": mult, "notes": notes, "skip": skip}


def apply(v, db=None, now: Optional[datetime] = None) -> Optional[dict]:
    """Применяет факторы к v.model['ml_home'] (с перенормировкой) до сверки
    с линией и EV. Возвращает факторы или None (выключено)."""
    if os.environ.get("FOOTY_HOCKEY_FACTORS", "1") == "0":
        return None
    f = factors(v, db, now)
    v.factors = f
    if f["mult"]["home"] == 1.0 and f["mult"]["away"] == 1.0:
        return f
    p = v.model.get("ml_home")
    if p is None:
        return f
    ph, pa = p * f["mult"]["home"], (1 - p) * f["mult"]["away"]
    v.model["ml_home"] = ph / (ph + pa)
    v.warnings.extend("🧩 " + n for n in f["notes"])
    if f["skip"]:
        v.warnings.append("⛔ SKIP: топ-бомбардир вне игры — победу этой команды "
                          "не советуем, наблюдение")
    return f
