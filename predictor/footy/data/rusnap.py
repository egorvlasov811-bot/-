"""Снимки линий российских контор и движение кэфов — бесплатно, без кредитов.

Каждый раз, когда бот берёт кэфы Пари/Фонбета/Марафона по матчу
(RuBooks.prices), линия пишется в SQLite, если изменилась с прошлого снимка.
Первый снимок — «открытие»: карточка показывает «⬇️ было 1.60».

`scan` — сканер по всей линии Пари (один запрос на всё): матчи, где с
первого снимка дня вероятность исхода/тотала 2.5 сдвинулась на N п.п.
Сдвиг в мягкой конторе — повод перепроверить, а не сигнал сам по себе:
обычно контора просто догоняет Pinnacle (составы, травмы).
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS ru_snaps (
  ts TEXT, book TEXT, home TEXT, away TEXT, day TEXT, odds TEXT
);
CREATE INDEX IF NOT EXISTS ru_snaps_key ON ru_snaps(book, home, away, day, ts);
"""


class SnapStore:
    def __init__(self, path: Optional[str] = None):
        self.path = path or os.environ.get("FOOTY_DB", "footy.db")
        self._db: Optional[sqlite3.Connection] = None

    @property
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
            self._db.executescript(SCHEMA)
        return self._db

    def put(self, book: str, home: str, away: str, day: str, odds: dict,
            ts: Optional[str] = None) -> bool:
        """Пишет снимок, если линия изменилась. True — записан."""
        js = json.dumps(_core(odds), sort_keys=True)
        last = self.db.execute("SELECT odds FROM ru_snaps WHERE book=? AND home=? AND away=? "
                               "AND day=? ORDER BY ts DESC LIMIT 1",
                               (book, home, away, day)).fetchone()
        if last and last[0] == js:
            return False
        ts = ts or datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.db.execute("INSERT INTO ru_snaps VALUES (?,?,?,?,?,?)", (ts, book, home, away, day, js))
        self.db.commit()
        return True

    def first(self, book: str, home: str, away: str, day: str) -> Optional[Tuple[str, dict]]:
        r = self.db.execute("SELECT ts, odds FROM ru_snaps WHERE book=? AND home=? AND away=? "
                            "AND day=? ORDER BY ts LIMIT 1", (book, home, away, day)).fetchone()
        return (r[0], json.loads(r[1])) if r else None


def _core(odds: dict) -> dict:
    """Что храним: исходы, двойные шансы, ОЗ, тоталы, инд. тоталы, ЖК, угловые."""
    return {k: v for k, v in (odds or {}).items()
            if k in ("1x2", "dc", "btts", "totals", "team1", "team2", "cards", "corners")}


def _implied(odds: dict) -> Dict[str, float]:
    """Вероятности без маржи по 1X2 и ТБ/ТМ 2.5 — для сканера."""
    out = {}
    x = odds.get("1x2") or {}
    if all(x.get(k) for k in ("home", "draw", "away")):
        s = sum(1 / x[k] for k in ("home", "draw", "away"))
        out.update({f"П{'1' if k == 'home' else 'X' if k == 'draw' else '2'}".replace("ПX", "X"):
                    (1 / x[k]) / s for k in ("home", "draw", "away")})
    t = (odds.get("totals") or {}).get("2.5") or {}
    if t.get("over") and t.get("under"):
        s = 1 / t["over"] + 1 / t["under"]
        out["ТБ 2.5"] = (1 / t["over"]) / s
    return out


def scan(rubooks, store: SnapStore, book: str = "pari", min_pp: float = 4.0,
         now: Optional[datetime] = None) -> List[dict]:
    """Снимок всей линии конторы + матчи, где рынок сдвинулся ≥ min_pp п.п.
    с первого снимка этого матча."""
    now = now or datetime.now(timezone.utc)
    out = []
    for e in rubooks.events(book):
        if e.start < now:
            continue
        day = e.start.date().isoformat()
        store.put(book, e.home, e.away, day, e.odds)
        f = store.first(book, e.home, e.away, day)
        if not f:
            continue
        p0, p1 = _implied(f[1]), _implied(e.odds)
        for k in p1:
            if k in p0 and abs(p1[k] - p0[k]) * 100 >= min_pp:
                out.append({"home": e.home, "away": e.away, "league": e.league,
                            "start": e.start.isoformat(), "market": k, "since": f[0],
                            "p0": p0[k], "p1": p1[k]})
    out.sort(key=lambda m: -abs(m["p1"] - m["p0"]))
    return out


def render_scan(moves: List[dict], top: int = 20) -> str:
    if not moves:
        return "Заметных движений нет (первый запуск дня только запоминает линию)."
    lines = ["📈 Движение линии Пари с первого снимка:"]
    for m in moves[:top]:
        d = (m["p1"] - m["p0"]) * 100
        lines.append(f"{m['home']} — {m['away']} ({m['league']}): {m['market']} "
                     f"{m['p0'] * 100:.0f}% → {m['p1'] * 100:.0f}% ({d:+.0f} п.п.)")
    lines.append("Сдвиг — повод перепроверить составы и цену, а не ставка сам по себе.")
    return "\n".join(lines)
