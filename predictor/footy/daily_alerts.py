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

from . import advice_journal, express as ex, journal, value_bets as vb

MSK = timezone(timedelta(hours=3))
LOG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "daily_alerts.log")
EMOJI = {"NHL": "🏒", "NBA": "🏀", "KHL": "🏒"}
LEAGUE_RU = {"NHL": "NHL", "NBA": "NBA", "KHL": "КХЛ"}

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


def render(rows: List[dict], decayed: Optional[List[dict]] = None,
           expresses: Optional[List[ex.ValueExpress]] = None,
           stopped: bool = False, journal_block: Optional[str] = None,
           lottery: Optional[List[dict]] = None, stake_mode: str = "fixed",
           gated: Optional[List[dict]] = None) -> str:
    """Сообщение по формату ТЗ: топ ординаров, рекомендуемые двойники/комбо,
    упавшие кэфы (⚠️), итоги журнала советов и правила риска. При stopped=True
    (2 луза подряд) ставки не рекомендуются — показываются только для наблюдения.
    lottery — позиции вне коридора 1.2–1.8 / от 2.00: блок «лотереи», без ставки.
    gated — ноги в гейт-бакете reliability: блок «переоценка модели», не для банка.
    Бейдж недооценённого бакета — серая строка-подсказка, стейк не меняет."""
    lines = ["🎯 *Топ валуи на сегодня*", ""]
    if stopped:
        lines += ["⛔ *СТОП на сегодня: 2 луза подряд.* Новые ординары и экспрессы "
                  "не открываем, список ниже — только для наблюдения.", ""]
    for league in ("NHL", "NBA", "KHL"):
        ls = [r for r in rows if r["league"] == league]
        if not ls:
            continue
        lines.append(f"{EMOJI[league]} *{LEAGUE_RU[league]}*")
        for i, r in enumerate(ls, 1):
            lines.append(f"{i}. {_esc(r['home'])} vs {_esc(r['away'])}")
            lines.append(f"   {vb.bet_label(r)} | Prob: {r['prob'] * 100:.1f}% | "
                         f"Кэф: {r['odds']:.2f} | EV: {r['ev'] * 100:+.2f}%")
            from . import stake
            stake_s = "0% (СТОП)" if stopped else \
                stake.recommend(r.get("prob_raw", r["prob"]), r["odds"],
                                mode=stake_mode)["text"]
            lines.append(f"   💰 Рекомендация: {stake_s} | "
                         f"⏰ Старт: {_start_msk(r['start'])} МСК")
            if r.get("badge"):
                lines.append(f"   ◽ {r['badge']}")
        lines.append("")
    if expresses and not stopped:
        lines.append(ex.render_value_markdown(expresses))
        lines.append("")
    elif expresses and stopped:
        lines.append("💎 Экспрессы скрыты: действует СТОП после 2 лузов подряд.")
        lines.append("")
    if lottery:
        lines.append("⚠️ *Лотереи (не для банка):* вне коридора 1.2–1.8 / от 2.00, "
                     "только для наблюдения")
        for r in lottery:
            lines.append(f"   • {_esc(r['home'])} vs {_esc(r['away'])}: "
                         f"{vb.bet_label(r)} | Кэф: {r['odds']:.2f} | "
                         f"EV: {r['ev'] * 100:+.2f}%")
        lines.append("")
    if gated:
        lines.append("⚠️ *Переоценка модели (не для банка):* гейт reliability, "
                     "CLV real_bets в бакете не подтверждён (n<30 или CLV≤0)")
        for r in gated:
            g = r["gate"]
            lines.append(f"   • {_esc(r['home'])} vs {_esc(r['away'])}: "
                         f"{vb.bet_label(r)} | Кэф: {r['odds']:.2f} | "
                         f"EV: {r['ev'] * 100:+.2f}% — переоценка модели "
                         f"(бакет {g['bucket']}, Δ{g['delta_pp']:+.1f}, "
                         f"песочница n={g['n']}) — не для банка")
        lines.append("")
    if decayed:
        lines.append("⚠️ *Кэф упал, EV исчез (не брать):*")
        for r in decayed:
            lines.append(f"   • {_esc(r['home'])} vs {_esc(r['away'])}: "
                         f"{vb.bet_label(r)} — кэф был {r['decay_from']:.2f}, "
                         f"EV {r['ev'] * 100:+.1f}%")
        lines.append("")
    if journal_block:
        lines.append(journal_block)
        lines.append("")
    lines += ["---",
              "⚠️ *Правила риск-менеджмента:*",
              "• Ординары: 0.5-0.7% банка; экспрессы: ≤0.5% (двойник) / ≤0.3% (тройник)",
              "• Экспрессы: только 2–3 независимых события, EV ноги ≥4%, общий EV ≥6%",
              "• Если 2 луза подряд (ординары + экспрессы) → СТОП"]
    return "\n".join(lines)


def _journal_block(db, now: datetime) -> Optional[str]:
    """Итоги из журнала советов для рассылки. Сначала picks.grade (бесплатные
    ESPN/NHL), чтобы вчерашние ставки были рассчитаны независимо от порядка
    таймеров; сбой журнала не должен ломать сами алерты."""
    try:
        from . import picks
        picks.grade(db, now=now)
        return advice_journal.alerts_block(db, now)
    except Exception as e:
        logger.error("journal: %s", e)
        return None


def _report_block(db, now: datetime) -> Optional[str]:
    """«Вчерашний отчёт» (settle_loop) в конец рассылки. Сбой отчёта не должен
    ломать сами алерты."""
    try:
        from . import settle_loop
        rep = settle_loop.morning_report(db, now=now)
        if not rep["summary"]["n"] and not rep["real"]:
            return None
        return settle_loop.render_report(rep)
    except Exception as e:
        logger.error("morning-report: %s", e)
        return None


def send_daily_picks(db=None, send: Optional[Callable[[int, str], None]] = None,
                     recipients: Optional[Sequence[int]] = None,
                     now: Optional[datetime] = None, limit: int = 10,
                     with_journal: bool = True, with_report: bool = True,
                     stake_mode: str = "fixed") -> int:
    """Ищет валуи и шлёт сообщение. Возвращает число найденных валуев."""
    _log()
    db = db or journal.connect()
    now = now or datetime.now(timezone.utc)
    stopped = vb._stopped_today(db, now.date().isoformat())
    rows, lottery, gated = vb.apply_card_filter(db, vb.find(db, limit=limit, now=now))
    decayed = vb.find_decayed(db)
    expresses = vb.find_value_expresses(db, limit=5, now=now)
    journal_block = _journal_block(db, now) if with_journal else None
    if rows or decayed or expresses or gated:
        text = render(rows, decayed, expresses, stopped=stopped,
                      journal_block=journal_block, lottery=lottery,
                      stake_mode=stake_mode, gated=gated)
    else:
        text = "🎯 *Топ валуи на сегодня*\n\nСегодня валуев нет 📭"
        if journal_block:
            text += "\n\n" + journal_block
    if with_report:
        report_block = _report_block(db, now)
        if report_block:
            text += "\n\n" + report_block
    if send is not None and recipients:
        for chat in recipients:
            try:
                send(chat, text)
            except Exception as e:
                logger.error("send %s: %s", chat, e)
    logger.info("%s валуев, %s экспрессов, %s decayed на %s", len(rows),
                len(expresses), len(decayed), now.date().isoformat())
    return len(rows)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="утренние алерты с валуями")
    ap.add_argument("--dry-run", action="store_true", help="только показать текст")
    ap.add_argument("--place", action="store_true",
                    help="записать виртуальные ставки контура (source='value')")
    ap.add_argument("--place-expresses", action="store_true",
                    help="записать и топ-экспрессы контура value")
    ap.add_argument("--no-journal", action="store_true",
                    help="без блока итогов журнала советов (и без picks.grade)")
    ap.add_argument("--no-report", action="store_true",
                    help="без «Вчерашнего отчёта» (settle_loop) в конце сообщения")
    ap.add_argument("--stake-mode", choices=["fixed", "kelly"], default="fixed",
                    help="размер ставки: fixed — тиры как сейчас (деф.), "
                         "kelly — ¼ Kelly с полом 0.5% и обрезкой по лимиту/экспозиции")
    ap.add_argument("--db", default=None)
    args = ap.parse_args(argv)
    from .cli import _load_dotenv
    _load_dotenv()
    db = journal.connect(args.db or journal.DEFAULT_DB)
    if args.place:
        n = vb.place_today(db)
        print(f"ставок контура записано: {n}")
    if args.place_expresses:
        n = vb.place_expresses(db)
        print(f"экспрессов контура записано: {n}")
    ids = [int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
           .replace(" ", "").split(",") if x]
    if args.dry_run or not ids:
        now = datetime.now(timezone.utc)
        stopped = vb._stopped_today(db, now.date().isoformat())
        rows, lottery, gated = vb.apply_card_filter(db, vb.find(db))
        decayed = vb.find_decayed(db)
        expresses = vb.find_value_expresses(db, limit=5)
        journal_block = None if args.no_journal else _journal_block(db, now)
        if rows or decayed or expresses or gated:
            text = render(rows, decayed, expresses, stopped=stopped,
                          journal_block=journal_block, lottery=lottery,
                          stake_mode=args.stake_mode, gated=gated)
        else:
            text = "🎯 *Топ валуи на сегодня*\n\nСегодня валуев нет 📭"
            if journal_block:
                text += "\n\n" + journal_block
        if not args.no_report:
            report_block = _report_block(db, now)
            if report_block:
                text += "\n\n" + report_block
        print(text)
        if not ids:
            print("(TELEGRAM_ALLOWED_IDS не задан — отправка пропущена)")
        return 0
    from .tgbot import _http_api
    api = _http_api(os.environ["TELEGRAM_BOT_TOKEN"])
    send = lambda chat, text: api("sendMessage", {
        "chat_id": chat, "text": text, "parse_mode": "Markdown",
        "disable_web_page_preview": True})
    n = send_daily_picks(db, send, ids, with_journal=not args.no_journal,
                         with_report=not args.no_report, stake_mode=args.stake_mode)
    print(f"отправлено, валуев: {n}")
    return 0
