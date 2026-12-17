"""Динамические снимки линий: почасовой агент ai.footy.line-snapshot-dynamic.

Проверяет footy.db (бесплатно, без API): если есть матчи NHL/NBA со стартом
через 1–3 часа — запускает `snapshot-all --sport nhl,nba --window 3`
(The Odds API, ~6 кредитов). Если матчей нет — выходит без запроса.
Ошибки/API-таймауты логируются, прогон не падает.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MSK = timezone(timedelta(hours=3))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "logs", "line_snapshot_dynamic.log")
WINDOW_LO_H = 1.0
WINDOW_HI_H = 3.0
SPORT_TABLES = {"nhl": "nhl_snapshots", "nba": "nba_snapshots"}
SUBPROCESS_TIMEOUT = 1800   # окно 3 ч — матчей мало, получаса с запасом


def _parse(s: str) -> datetime:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def upcoming_in_window(db: sqlite3.Connection, now: Optional[datetime] = None,
                       lo: float = WINDOW_LO_H, hi: float = WINDOW_HI_H) -> List[dict]:
    """Матчи NHL/NBA из последних снимков (MAX(id) на игру) со стартом
    через lo..hi часов от now. Только чтение БД — кредиты не тратятся."""
    now = now or datetime.now(timezone.utc)
    out: List[dict] = []
    for sport, table in SPORT_TABLES.items():
        try:
            rows = db.execute(
                f"SELECT home, away, start FROM {table} WHERE id IN "
                f"(SELECT MAX(id) FROM {table} GROUP BY game_id) AND start >= ?",
                (now.isoformat(),)).fetchall()
        except sqlite3.OperationalError:
            continue                    # таблиц вида спорта нет — пропускаем
        for home, away, start in rows:
            try:
                dt = (_parse(start) - now).total_seconds() / 3600
            except ValueError:
                continue
            if lo <= dt <= hi:
                out.append({"sport": sport, "home": home, "away": away, "start": start})
    return out


def _log(msg: str) -> None:
    stamp = datetime.now(MSK).strftime("%F %T МСК")
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"[{stamp}] {msg}\n")


def run(db_path: Optional[str] = None, now: Optional[datetime] = None) -> dict:
    """Проверка окна 1–3 ч и запуск снимка. Результат — в лог и в возврате."""
    db_path = db_path or os.path.join(ROOT, "footy.db")
    db = sqlite3.connect(db_path)
    try:
        matches = upcoming_in_window(db, now)
    finally:
        db.close()
    if not matches:
        _log("матчей NHL/NBA со стартом через 1–3 ч нет — пропуск, 0 кредитов")
        return {"matches": [], "ran": False, "code": None, "tail": ""}
    desc = ", ".join(f"{m['sport']}: {m['home']}–{m['away']} ({m['start']})"
                     for m in matches)
    _log(f"окно 1–3 ч: {len(matches)} матч(ей) — {desc}; запускаю snapshot-all")
    env = {**os.environ, "FOOTY_ODDS_CACHE_TTL": "0"}
    try:
        p = subprocess.run([sys.executable, "-m", "footy", "snapshot-all",
                            "--sport", "nhl,nba", "--window", "3"],
                           cwd=ROOT, env=env, capture_output=True, text=True,
                           timeout=SUBPROCESS_TIMEOUT)
        tail = (p.stdout + "\n" + p.stderr).strip()[-600:]
        _log(f"snapshot-all: код {p.returncode}; {tail}")
        if p.returncode == 0:
            try:   # lag-уведомления подписчикам /subscribe — сбой не ломает снимок
                from . import signal_notify
                n = signal_notify.notify(db_path)
                _log(f"lag-уведомлений отправлено: {n}")
            except Exception as e:
                _log(f"signal notify: {type(e).__name__}: {e}")
        return {"matches": matches, "ran": True, "code": p.returncode, "tail": tail}
    except Exception as e:              # таймаут/сбой API — лог, не падение
        _log(f"snapshot-all не выполнен: {type(e).__name__}: {e}")
        return {"matches": matches, "ran": True, "code": -1,
                "tail": f"{type(e).__name__}: {e}"}
