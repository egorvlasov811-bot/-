"""Lag-уведомления подписчикам бота после динамического снимка.

Подписка /subscribe [sport] [min_ev] (sport nhl|nba|khl|all, min_ev 1/2/3/5)
хранится в bot_subscriptions. После успешного динамического снимка
(snapshot_scheduler) ищутся lag-сигналы (окно 60–120 мин, стык фикс/динамик
до 180, EV ≥2%, коридор 1.2–1.8) и шлются ТОЛЬКО подписчикам под фильтр. Один сигнал = одно
уведомление: дедуп по (game_id, market, side, point, day) в signal_sent.
Сбой отправки логируется, прогон снимка не ломает.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional

MSK = timezone(timedelta(hours=3))
MIN_EV = 0.02
PRICE_LO, PRICE_HI = 1.2, 1.8
GAP_LO = 60                  # верх окна — pari_lag.MAX_GAP_MIN (стык до 180)
TOP = 10
SPORT_TAG = {"hockey": "NHL", "basketball": "NBA", "khl": "КХЛ"}
SUB_SPORTS = {"nhl": "hockey", "nba": "basketball", "khl": "khl", "all": "all"}
MIN_EVS = (1, 2, 3, 5)

SCHEMA = """
CREATE TABLE IF NOT EXISTS bot_subscriptions (
  chat_id INTEGER PRIMARY KEY, sport TEXT NOT NULL DEFAULT 'all',
  min_ev REAL NOT NULL DEFAULT 2, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS signal_sent (
  game_id INTEGER, market TEXT, side TEXT, point TEXT, day TEXT,
  PRIMARY KEY (game_id, market, side, point, day)
);
"""


def connect(db_path: Optional[str] = None):
    from . import journal
    db = journal.connect(db_path or journal.DEFAULT_DB)
    db.executescript(SCHEMA)
    return db


def subscribe(db, chat_id: int, sport: str = "all", min_ev: float = 2) -> None:
    db.execute("INSERT INTO bot_subscriptions (chat_id, sport, min_ev, updated_at) "
               "VALUES (?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
               "sport=excluded.sport, min_ev=excluded.min_ev, updated_at=excluded.updated_at",
               (chat_id, sport, float(min_ev),
                datetime.now(timezone.utc).isoformat(timespec="seconds")))
    db.commit()


def unsubscribe(db, chat_id: int) -> bool:
    cur = db.execute("DELETE FROM bot_subscriptions WHERE chat_id=?", (chat_id,))
    db.commit()
    return cur.rowcount > 0


def signals(db_path: Optional[str] = None, now: Optional[datetime] = None) -> List[dict]:
    """Lag-сигналы за день под фильтр уведомлений: EV ≥2%, коридор 1.2–1.8,
    окно 60–120 мин (стык фикс/динамик pari_lag расширяет до 180); топ-10 по EV."""
    from . import pari_lag
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(MSK).date().isoformat()
    out = []
    for s in pari_lag.find(db_path, min_ev=MIN_EV, min_gap=GAP_LO,
                           max_gap=pari_lag.MAX_GAP_MIN):
        if not (PRICE_LO <= s["price"] <= PRICE_HI):
            continue
        try:
            t = datetime.fromisoformat(s["taken_at"].replace("Z", "+00:00"))
            if t.astimezone(MSK).date().isoformat() != day:
                continue
        except (ValueError, AttributeError):
            continue
        out.append(s)
    return out[:TOP]


def render_signal(s: dict) -> str:
    from .dashboard import _sel_label
    from .ru_names import ru
    label = _sel_label(s["market"], s["side"], s["point"], s["home"], s["away"])
    try:
        start = datetime.fromisoformat(s["start"].replace("Z", "+00:00"))
        ko = start.astimezone(MSK).strftime("%d.%m %H:%M")
    except (ValueError, AttributeError):
        ko = s.get("start", "")[:16]
    m = s.get("mins_to_start", 10 ** 9)
    soon = (f" | ⏰ скоро старт (через {m} мин)" if 0 <= m < 30
            else f" | старт через {m} мин")   # find() — только прематч
    return (f"⚡ [{SPORT_TAG.get(s['sport'], s['sport'])}] {ru(s['home'])} — {ru(s['away'])}: "
            f"{label} @{s['price']:.2f} (Пари) | Pinnacle {s['odds0']:.2f}→{s['odds1']:.2f} "
            f"за {s['gap_min']}м | EV {s['ev'] * 100:+.0f}% | старт {ko} МСК{soon}")


def notify(db_path: Optional[str] = None,
           send: Optional[Callable[[int, str], None]] = None,
           now: Optional[datetime] = None) -> int:
    """Шлёт новые lag-сигналы подписчикам под фильтр. Возвращает число
    отправленных уведомлений. Без TELEGRAM_BOT_TOKEN/send — только лог."""
    now = now or datetime.now(timezone.utc)
    db = connect(db_path)
    sigs = signals(db_path, now)
    if not sigs:
        return 0
    subs = [dict(r) for r in db.execute("SELECT * FROM bot_subscriptions").fetchall()]
    if send is None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if token and subs:
            from .tgbot import _http_api
            api = _http_api(token)

            def send(chat, text):
                api("sendMessage", {"chat_id": chat, "text": text,
                                    "disable_web_page_preview": True})
        else:
            send = None
    day = now.astimezone(MSK).date().isoformat()
    sent = 0
    for s in sigs:
        cur = db.execute("INSERT OR IGNORE INTO signal_sent "
                         "(game_id, market, side, point, day) VALUES (?,?,?,?,?)",
                         (s["game_id"], s["market"], s["side"], s["point"], day))
        db.commit()
        if cur.rowcount == 0:
            continue                    # уже уведомляли об этом сигнале сегодня
        text = render_signal(s)
        for sub in subs:
            sp = SUB_SPORTS.get(sub["sport"], "all")
            if sp != "all" and sp != s["sport"]:
                continue
            if s["ev"] * 100 + 1e-9 < sub["min_ev"]:
                continue
            if send is None:
                print(f"signal (нет отправителя): {text}")
                continue
            try:
                send(sub["chat_id"], text)
                sent += 1
            except Exception as e:
                print(f"signal send {sub['chat_id']}: {type(e).__name__}: {e}")
    return sent
