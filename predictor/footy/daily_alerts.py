"""Утренние алерты с валуями (Блок 4 ТЗ): каждое утро 09:00 МСК в Telegram.

Берёт контур value betting (value_bets.find: EV ≥ 3% на будущие матчи НХЛ/НБА)
и шлёт ТОП-10 по EV всем из TELEGRAM_ALLOWED_IDS. Если валуев нет — шлёт
«Сегодня валуев нет». Лог — logs/daily_alerts.log.

Запуск: таймер launchd ai.footy.daily-alerts (08:00 по локальному времени
машины = 09:00 МСК) или вручную: python -m footy daily-alerts [--dry-run].
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Sequence

from . import journal, value_bets as vb

MSK = timezone(timedelta(hours=3))
LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "daily_alerts.log")
EMOJI = {"NHL": "🏒", "NBA": "🏀"}

logger = logging.getLogger("daily_alerts")


def _log() -> None:
    if not logger.handlers:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        h = logging.FileHandler(LOG, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(h)
        logger.setLevel(logging.INFO)


def _esc(s: str) -> str:
    return str(s).replace("*", "\\*").replace("_", "\\_").replace("`", "\\`")


def _start_msk(start: str) -> str:
    try:
        t = datetime.fromisoformat(start.replace("Z", "+00:00"))
    except ValueError:
        return start[:16]
    return t.astimezone(MSK).strftime("%d.%m %H:%M")


def render(rows: List[dict]) -> str:
    """Сообщение по формату ТЗ: блоки по лигам, нумерация, правила риска."""
    lines = ["🎯 *Топ валуи на сегодня*", ""]
    for league in ("NHL", "NBA"):
        ls = [r for r in rows if r["league"] == league]
        if not ls:
            continue
        lines.append(f"{EMOJI[league]} *{league}*")
        for i, r in enumerate(ls, 1):
            lines.append(f"{i}. {_esc(r['home'])} vs {_esc(r['away'])}")
            lines.append(f"   {vb.bet_label(r)} | Prob: {r['prob'] * 100:.1f}% | "
                         f"Кэф: {r['odds']:.2f} | EV: {r['ev'] * 100:+.2f}%")
            lines.append(f"   💰 Рекомендация: {r['stake_pct'] * 100:.1f}% банка | "
                         f"⏰ Старт: {_start_msk(r['start'])} МСК")
        lines.append("")
    lines += ["---",
              "⚠️ *Правила риск-менеджмента:*",
              "• Максимум 3-4 ставки в день",
              "• 0.5-1% банка на ставку",
              "• Если 2 луза подряд → СТОП"]
    return "\n".join(lines)


def send_daily_picks(db=None, send: Optional[Callable[[int, str], None]] = None,
                     recipients: Optional[Sequence[int]] = None,
                     now: Optional[datetime] = None, limit: int = 10) -> int:
    """Ищет валуи и шлёт сообщение. Возвращает число найденных валуев."""
    _log()
    db = db or journal.connect()
    now = now or datetime.now(timezone.utc)
    rows = vb.find(db, limit=limit)
    text = render(rows) if rows else "🎯 *Топ валуи на сегодня*\n\nСегодня валуев нет 📭"
    if send is not None and recipients:
        for chat in recipients:
            try:
                send(chat, text)
            except Exception as e:
                logger.error("send %s: %s", chat, e)
    logger.info("%s валуев на %s", len(rows), now.date().isoformat())
    return len(rows)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="утренние алерты с валуями")
    ap.add_argument("--dry-run", action="store_true", help="только показать текст")
    ap.add_argument("--place", action="store_true",
                    help="записать виртуальные ставки контура (source='value')")
    ap.add_argument("--db", default=None)
    args = ap.parse_args(argv)
    from .cli import _load_dotenv
    _load_dotenv()
    db = journal.connect(args.db or journal.DEFAULT_DB)
    if args.place:
        n = vb.place_today(db)
        print(f"ставок контура записано: {n}")
    ids = [int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
           .replace(" ", "").split(",") if x]
    if args.dry_run or not ids:
        rows = vb.find(db)
        print(render(rows) if rows else "🎯 *Топ валуи на сегодня*\n\nСегодня валуев нет 📭")
        if not ids:
            print("(TELEGRAM_ALLOWED_IDS не задан — отправка пропущена)")
        return 0
    from .tgbot import _http_api
    api = _http_api(os.environ["TELEGRAM_BOT_TOKEN"])
    send = lambda chat, text: api("sendMessage", {
        "chat_id": chat, "text": text, "parse_mode": "Markdown",
        "disable_web_page_preview": True})
    n = send_daily_picks(db, send, ids)
    print(f"отправлено, валуев: {n}")
    return 0
