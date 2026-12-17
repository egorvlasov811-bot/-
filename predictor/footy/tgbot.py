"""Telegram-бот: `python -m footy bot` (long polling, без внешних библиотек).

Нужен TELEGRAM_BOT_TOKEN в .env (токен от @BotFather). Чтобы бот отвечал
только тебе, задай TELEGRAM_ALLOWED_IDS=123456789 (свой user id, можно
через запятую несколько).

Что умеет:
  /start, /leagues — выбор турнира кнопками -> ближайшие матчи -> разбор;
  «Arsenal - Chelsea» или «Arsenal - Chelsea PL» — разбор любого матча
  (турнир по умолчанию — PL; коды: CL, PL, PD, BL1, SA, FL1, ELC, DED, PPL).
"""

from __future__ import annotations

import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional, Set, Dict

from .data import history
from .service import FootyService, format_text, _fmt_kickoff

ApiCall = Callable[[str, dict], dict]


def st_esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

HELP = ("⚽ <b>footy</b> — статистический разбор матчей.\n\n"
        "Выбери турнир кнопкой или напиши матч: <code>Arsenal - Chelsea</code>\n"
        "С турниром: <code>Real Madrid - Barcelona PD</code>, хоккей: "
        "<code>Toronto - Boston NHL</code>, баскетбол: <code>Boston - Detroit NBA</code>\n\n"
        "/today — лучшие ставки и экспрессы на сегодня. Утром в 9:00 МСК "
        "присылаю итоги вчерашних ставок.\n"
        "/express — экспрессы с максимальным шансом захода.\n"
        "/tips — прогнозы проверенных каперов (футбол, хоккей), "
        "сверенные с линией.\n"
        "/stats — журнал: точность прогнозов и CLV на реальных матчах (футбол и NHL); "
        "сверху — реальные ставки (real_bets) за день/неделю по когортам.\n"
        "/signals — ⚡ последние lag-сигналы за день (Pinnacle сдвинулась, Пари ещё нет).\n"
        "/subscribe [спорт] [мин. EV] — уведомления о lag-сигналах после снимков линии: "
        "спорт nhl|nba|khl|all, EV 1|2|3|5 (пример: /subscribe nhl 2); /subscribe off — выкл.\n"
        "/coupon — калькулятор купона: пришли ставки строками "
        "(<code>Ливерпуль - Вильярреал: Ливерпуль не проиграет и обе забьют 1.90</code>) — "
        "посчитаю шанс, честный кэф и стоит ли брать (одинар, комбо, экспресс).\n"
        "/bet — записать свою ставку (одинар или экспресс), бот сам проверит итог.\n"
        "/app — 🎰 песочница: ставки виртуальными монетами по линии Пари (мини-апп); "
        "пустить друга: /sbadd ID.\n"
        "/review — 🧠 разбор: калибровка, почему не зашло, что перестаю советовать, безопасная ставка "
        "(приходит и утром).\n/bankroll 3000 — твой банк для расчёта ставки и лимита.\n"
        "/lab — 🧪 лаборатория: какие рынки (Ж/К, ТБ, ТМ, угловые) реально в плюсе по цене Пари.\n"
        "/limit 1000 — лимит проигрыша на день: после каждой /bet покажу, сколько осталось.\n"
        "/tip — прогноз капера (вручную): бот покажет его в карточке и посчитает, как капер заходит.\n"
        "/bank — виртуальный банк footy: 5 000 → 100 000 без денег, ставки на выбор бота.\n"
        "/mybets — архив: как заходят мои советы и твои ставки, по рынкам.\n"
        "/moves — куда двигалась линия Пари с утра.\n"
        "/books — где ставить: какие конторы дают цену ближе к честной.\n"
        "/credits — сколько осталось кредитов The Odds API.\n\n"
        "Модель даёт вероятности, а не гарантии. На истории букмекерская "
        "линия точнее модели — расхождения с ней это сигнал, а не верняк.")

_MATCH_RE = re.compile(r"^\s*(.+?)\s+(?:-|–|—|vs\.?)\s+(.+?)(?:\s+([A-Za-z0-9]{1,4}))?\s*$")


def _http_api(token: str) -> ApiCall:
    import requests
    base = f"https://api.telegram.org/bot{token}/"

    def call(method: str, payload: dict) -> dict:
        timeout = payload.get("timeout", 0) + 15
        r = requests.post(base + method, json=payload, timeout=timeout)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description')}")
        return data
    return call


def parse_match_text(text: str):
    """«Arsenal - Chelsea PL» -> ('Arsenal', 'Chelsea', 'PL'); иначе None."""
    m = _MATCH_RE.match(text or "")
    if not m:
        return None
    home, away, code = m.group(1), m.group(2), m.group(3)
    if code and code.upper() in ("NHL", "NBA"):
        return home.strip(), away.strip(), code.upper()
    if code:
        try:
            code = history.league(code).code
        except ValueError:
            away, code = f"{away} {code}", None  # это часть названия
    return home.strip(), away.strip(), code or "PL"


class Bot:
    def __init__(self, service: FootyService, api: ApiCall,
                 allowed: Optional[Set[int]] = None, workers: int = 4):
        self.service = service
        self.api = api
        self.allowed = allowed or set()
        self.last: Dict[int, dict] = {}     # последний разбор чата — для «Подробный разбор»
        self.last_back: Dict[int, list] = {}
        self._tl = threading.local()        # нажатая кнопка: отвечаем правкой ЭТОГО сообщения
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.offset = 0

    # --------------------------------------------------------- отправка
    def send(self, chat_id: int, text: str, buttons=None) -> None:
        """Ответ на кнопку — правка того же сообщения (без флуда); иначе новое."""
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        edit = getattr(self._tl, "edit", None)
        if edit and edit[0] == chat_id and len(text) <= 4096:
            try:
                r = self.api("editMessageText", {**payload, "message_id": edit[1]})
                if not isinstance(r, dict) or r.get("ok", True):
                    return
                if "not modified" in str(r.get("description", "")):
                    return
            except Exception as e:
                if "not modified" in str(e):
                    return
        self.api("sendMessage", payload)

    def _credits_line(self) -> str:
        op = getattr(self.service, "odds_provider", None)
        left = op.remaining() if op is not None and hasattr(op, "remaining") else None
        return f"\n\n<i>Кредитов The Odds API осталось: {left} из 500 в месяц.</i>" \
            if left is not None else ""

    @staticmethod
    def back(to: str, text: str = "⬅️ Назад") -> list:
        """Строка клавиатуры «назад» (+ в главное меню, если назад — не меню)."""
        row = [{"text": text, "callback_data": to}]
        if to != "menu":
            row.append({"text": "🏠 Меню", "callback_data": "menu"})
        return [row]

    TILES = {"CL": "🏆 Лига чемпионов", "EL": "🏆 Лига Европы", "ECL": "🏆 Лига конференций",
             "PL": "🏴 АПЛ", "ELC": "🏴 Чемпионшип", "PD": "🇪🇸 Ла Лига",
             "BL1": "🇩🇪 Бундеслига", "SA": "🇮🇹 Серия А", "FL1": "🇫🇷 Лига 1",
             "DED": "🇳🇱 Эредивизи", "PPL": "🇵🇹 Португалия", "BSA": "🇧🇷 Бразилия",
             "ARG": "🇦🇷 Аргентина", "MLS": "🇺🇸 MLS", "LMX": "🇲🇽 Лига MX",
             "J1": "🇯🇵 Япония J1", "CSL": "🇨🇳 Китай"}

    def leagues_keyboard(self):
        rows, row = [], []
        for c in self.service.competitions():
            row.append({"text": self.TILES.get(c["code"]) or c["name"],
                        "callback_data": f"c:{c['code']}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": "🏒 NHL", "callback_data": "hl"},
                     {"text": "🏀 NBA", "callback_data": "bl"}])
        return rows

    @property
    def hockey(self):
        if not hasattr(self, "_hockey"):
            from .hockey_service import HockeyService
            self._hockey = HockeyService(getattr(self.service, "odds_provider", None))
        return self._hockey

    def express_keyboard(self):
        rows = [[{"text": "Самые надёжные (48 ч)", "callback_data": "x:ALL:48"}],
                [{"text": "Кэф ~2", "callback_data": "x:ALL:48:2"},
                 {"text": "Кэф ~3", "callback_data": "x:ALL:48:3"},
                 {"text": "Кэф ~5", "callback_data": "x:ALL:48:5"}],
                [{"text": "Самые надёжные (24 ч)", "callback_data": "x:ALL:24"}]]
        row = []
        for code in ("CL", "PL", "PD", "BL1", "SA", "FL1"):
            name = history.league(code).name.split("—")[-1].strip()
            row.append({"text": name, "callback_data": f"x:{code}:72"})
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        return rows

    # --------------------------------------------------------- обработка
    def handle(self, upd: dict) -> None:
        if "callback_query" in upd:
            q = upd["callback_query"]
            user = (q.get("from") or {}).get("id")
            chat = ((q.get("message") or {}).get("chat") or {}).get("id")
            try:
                self.api("answerCallbackQuery", {"callback_query_id": q["id"]})
            except Exception:
                pass
            if not self._ok(user, chat):
                return
            mid = (q.get("message") or {}).get("message_id")
            self._tl.edit = (chat, mid) if mid else None
            try:
                self._safe(chat, self.on_callback, chat, q.get("data", ""))
            finally:
                self._tl.edit = None
            return
        msg = upd.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        user = (msg.get("from") or {}).get("id")
        text = (msg.get("text") or "").strip()
        if not chat or not text:
            return
        if self.allowed and user not in self.allowed and self._sandbox_only(user):
            self._safe(chat, self._sandbox, chat, "/app")   # гость песочницы: только мини-апп
            return
        if not self._ok(user, chat):
            return
        self._safe(chat, self.on_text, chat, text)

    @staticmethod
    def _sandbox_only(user) -> bool:
        try:
            from . import sandbox as sb
            return bool(user) and sb.allowed(sb.connect(), int(user))
        except Exception:
            return False

    def _ok(self, user, chat) -> bool:
        if not self.allowed or user in self.allowed:
            return True
        if chat:
            self.send(chat, f"Бот приватный. Твой Telegram ID: <code>{user}</code> — "
                            "отправь его владельцу бота, чтобы получить доступ.")
        return False

    def _safe(self, chat: int, fn, *args) -> None:
        try:
            fn(*args)
        except Exception as e:
            self.send(chat, f"Не получилось: {type(e).__name__}: {e}")

    @property
    def basketball(self):
        if not hasattr(self, "_basketball"):
            from .basketball_service import BasketballService
            self._basketball = BasketballService(getattr(self.service, "odds_provider", None))
        return self._basketball

    def _hockey_analyze(self, g, chat: Optional[int] = None):
        """Разбор NHL + запись в журнал (из тех же кэфов, без лишних кредитов)."""
        v = self.hockey.analyze(g)
        if chat is not None:
            try:   # после игры — «📋 Итог матча»
                from . import match_recap, picks
                match_recap.remember(picks.connect(), chat, "hockey", g.home, g.away, g.start,
                                     match_recap.hockey_items(v))
            except Exception as e:
                print(f"recap: {e}")
        try:
            from . import hockey_journal as hj
            if v.bets:
                hj.record(hj.connect(), v)
        except Exception as e:
            print(f"nhl journal: {e}")
        return v

    def _basketball_analyze(self, g):
        """Разбор NBA + запись в журнал (из тех же кэфов, без лишних кредитов)."""
        v = self.basketball.analyze(g)
        try:
            from . import basketball_journal as bj
            if v.bets:
                bj.record(bj.connect(), v)
        except Exception as e:
            print(f"nba journal: {e}")
        return v

    def on_text(self, chat: int, text: str) -> None:
        low = text.lower()
        if low.startswith(("/bet", "/ставка", "/mybet")):
            from . import picks
            body = re.sub(r"^\s*/(bet|ставка|mybet)\w*(@\w+)?\s*", "", text, flags=re.I)
            if not body.strip():
                self.send(chat, st_esc(picks.user_help()))
                return
            cid, c = picks.record_user(picks.connect(), body)
            if cid is None:
                self.send(chat, "Не понял ставку.\n" + st_esc("\n".join(c.errors)) + "\n\n"
                          + st_esc(picks.user_help()))
                return
            legs = "\n".join(f"• {h} — {a}: {b}" + (f" @ {x:g}" if x else "")
                             for h, a, b, x, _ in c.legs)
            tail = []
            if c.stake:
                tail.append(f"сумма {c.stake:g}₽")
            if c.price:
                tail.append(f"кэф {c.price:g}")
            tail.append({"win": "итог: выигрыш", "loss": "итог: проигрыш",
                         "cashout": f"продано за {c.cashout:g}₽"}.get(c.outcome or "",
                                                                     "итог проверю сам по счёту"))
            try:
                lim = "\n\n" + picks.limit_text(picks.day_risk(picks.connect()))
            except Exception as e:
                print(f"limit: {e}")
                lim = ""
            try:   # риск-слой: текущая экспозиция дня перед подтверждением
                from . import exposure
                ex = exposure.badge(exposure.report(picks.connect()))
                if ex:
                    lim += "\n🧮 " + st_esc(ex)
            except Exception as e:
                print(f"exposure: {e}")
            self.send(chat, f"📒 Записал купон №{cid}:\n{st_esc(legs)}\n<i>{', '.join(tail)}</i>"
                      + (("\n⚠️ " + st_esc("; ".join(c.errors))) if c.errors else "") + lim)
            return
        if low.startswith(("/app", "/sandbox", "/песочница", "/sbadd", "/sbdel")):
            self._sandbox(chat, text)
            return
        if low.startswith(("/review", "/разбор")):
            from . import picks, review
            db = picks.connect()
            try:
                picks.grade(db)
            except Exception as e:
                print(f"picks grade: {e}")
            self.send(chat, review.run(db))
            return
        if low.startswith(("/bankroll", "/банкролл")):
            from . import picks, review
            db = picks.connect()
            arg = re.sub(r"^\s*/(bankroll|банкролл)\w*(@\w+)?\s*", "", text, flags=re.I).strip().lower()
            m = re.match(r"^(\d+(?:[.,]\d+)?)\s*(auto|авто)?$", arg)
            if arg in ("off", "0", "выкл"):
                review.set_bankroll(db, None)
                self.send(chat, "Банк сброшен.")
            elif m:
                review.set_bankroll(db, float(m.group(1).replace(",", ".")), bool(m.group(2)))
                self.send(chat, f"💼 Банк {float(m.group(1).replace(',', '.')):g}₽"
                          + (" · дневной лимит буду ставить сам каждое утро" if m.group(2) else "")
                          + ". Безопасный размер ставки — в /review.")
            else:
                self.send(chat, "Пример: <code>/bankroll 3000</code> или <code>/bankroll 3000 auto</code>.")
            return
        if low.startswith(("/lab", "/лаб")):
            from . import sandbox as sb
            db = sb.connect()
            try:
                sb.settle(db)
            except Exception as e:
                print(f"lab settle: {e}")
            self.send(chat, "<pre>" + st_esc(sb.lab_report(db)) + "</pre>")
            return
        if low.startswith(("/limit", "/лимит")):
            from . import picks
            db = picks.connect()
            arg = re.sub(r"^\s*/(limit|лимит)\w*(@\w+)?\s*", "", text, flags=re.I).strip().lower()
            if arg in ("off", "выкл", "0", "нет"):
                picks.set_limit(db, None)
            elif arg:
                try:
                    picks.set_limit(db, float(arg.replace(",", ".").rstrip("₽р ")))
                except ValueError:
                    self.send(chat, "Пример: <code>/limit 1000</code> — лимит проигрыша на день, "
                                    "<code>/limit off</code> — выключить.")
                    return
            try:
                picks.grade(db)
            except Exception as e:
                print(f"picks grade: {e}")
            self.send(chat, "🧯 " + picks.limit_text(picks.day_risk(db)))
            return
        if low.startswith(("/tip", "/кап")):
            from . import manual_tips as mt, picks
            body = re.sub(r"^\s*/(tip|кап)\w*(@\w+)?\s*", "", text, flags=re.I)
            if not body.strip():
                self.send(chat, st_esc(mt.HELP))
                return
            prof, n, errs = mt.record(picks.connect(), body)
            self.send(chat, f"📝 Записал прогнозов капера {st_esc(prof)}: {n}. Итог проверю сам по счёту."
                      + (("\n⚠️ " + st_esc("; ".join(errs))) if errs else ""))
            return
        if low.startswith(("/bank", "/банк")):
            from . import vbank
            db = vbank.connect()
            from . import picks as pk
            pk.grade(db)
            self.send(chat, vbank.render(db))
            return
        if low.startswith(("/mybets", "/archive", "/архив")):
            from . import picks
            db = picks.connect()
            try:
                picks.grade(db)
            except Exception as e:
                print(f"picks grade: {e}")
            from . import paper, manual_tips
            text = picks.render(picks.report(db)) + "\n\n" + \
                paper.render(db) + "\n\n" + manual_tips.report(db) + "\n\n" + \
                picks.render_cards(picks.cards_calibration(db))
            self.send(chat, "<pre>" + st_esc(text) + "</pre>")
            return
        if low.startswith("/moves"):
            from .data.rusnap import SnapStore, render_scan, scan
            if self.service.ru_books is None:
                self.send(chat, "Российские конторы выключены (FOOTY_RU_BOOKS).")
                return
            self.send(chat, "<pre>" + st_esc(render_scan(scan(self.service.ru_books, SnapStore())))
                      + "</pre>")
            return
        if low.startswith(("/coupon", "/kupon", "купон", "/купон")) or \
                (":" in text and not text.startswith("/")):
            from . import coupon
            body = re.sub(r"^\s*/?(coupon|kupon|купон)(@\w+)?\s*", "", text, flags=re.I)
            if body.strip():
                self.send(chat, "Считаю купон… (первый раз до минуты)")
            self.send(chat, coupon.render(coupon.evaluate(self.service, body)))
            return
        if low.startswith("/preliminary"):
            from . import preliminary_picks as pp
            picks = pp.collect_picks(pp.connect())
            self.send(chat, pp.render(picks, min_ev=pp.BOT_MIN_EV))
            return
        if low.startswith("/signals"):
            from . import signal_notify as sn
            sigs = sn.signals()
            if not sigs:
                self.send(chat, "⚡ Lag-сигналов за день нет (окно 60–120 мин, "
                                "стык фикс/динамик до 180, EV ≥2%, коридор 1.2–1.8).")
            else:
                self.send(chat, "\n".join(sn.render_signal(s) for s in sigs))
            return
        if low.startswith("/subscribe"):
            from . import signal_notify as sn
            arg = re.sub(r"^\s*/subscribe\w*(@\w+)?\s*", "", text, flags=re.I).strip().lower()
            db = sn.connect()
            if arg in ("off", "выкл", "stop"):
                ok = sn.unsubscribe(db, chat)
                self.send(chat, "🔕 Подписка на lag-сигналы выключена." if ok
                          else "Подписки не было.")
                return
            parts = arg.split()
            sport = parts[0] if parts else "all"
            if sport not in sn.SUB_SPORTS:
                self.send(chat, "Спорт: nhl | nba | khl | all. Пример: "
                                "<code>/subscribe nhl 2</code>")
                return
            try:
                min_ev = int(parts[1]) if len(parts) > 1 else 2
            except ValueError:
                min_ev = 0
            if min_ev not in sn.MIN_EVS:
                self.send(chat, "Минимальный EV: 1 | 2 | 3 | 5 (%). Пример: "
                                "<code>/subscribe all 3</code>")
                return
            sn.subscribe(db, chat, sport, min_ev)
            self.send(chat, f"🔔 Подписка: lag-сигналы {sport.upper()}, EV ≥{min_ev}%. "
                            "Уведомления приходят после снимков линии (каждый час "
                            "при матчах через 1–3 ч). Выключить: /subscribe off")
            return
        if text.startswith("/stats"):
            from . import journal
            from . import hockey_journal as hj
            from . import basketball_journal as bj
            from . import real_bets as rb
            db = journal.connect()
            hdb = hj.connect()
            bdb = bj.connect()
            try:
                hj.update_results(hdb, self.hockey.data)
            except Exception as e:
                print(f"nhl results: {e}")
            try:
                bj.update_results(bdb, self.basketball.data)
            except Exception as e:
                print(f"nba results: {e}")
            try:
                brief = rb.render_brief(rb.connect())
            except Exception as e:
                print(f"real_bets brief: {e}")
                brief = ""
            text = (brief + "\n\n" if brief else "") + \
                journal.render_report(journal.report(db)) + "\n\n" + \
                journal.render_picks_clv(journal.picks_clv(db)) + "\n\n" + \
                journal.render_calibration(journal.calibration(db)) + "\n\n" + \
                hj.render_report(hj.report(hdb)) + "\n\n" + \
                bj.render_report(bj.report(bdb))
            self.send(chat, "<pre>" + text.replace("&", "&amp;").replace("<", "&lt;")
                      + "</pre>")
            return
        if text.startswith("/tips"):
            from . import tips_service as ts
            self.send(chat, "Собираю прогнозы каперов и сверяю с линией… (до минуты)")
            cands, stats = ts.collect(self.service)
            text = ts.render(cands, stats)
            for i in range(0, len(text), 3900):  # лимит Telegram — 4096 символов
                self.send(chat, text[i:i + 3900])
            return
        if text.startswith("/today"):
            from . import digest
            from .service import EXPRESS_COMPS
            self.send(chat, "Собираю подборку на сегодня… (до минуты)")
            analyses: list = []
            picks, expresses, n = digest.build_today(self.service, EXPRESS_COMPS,
                                                     analyses_out=analyses)
            self.send(chat, (digest.today_text(picks, expresses, n, analyses) if n else
                             "Сегодня в ЛЧ и топ-5 лигах матчей с линией нет.")
                      + self._credits_line())
            if n:
                try:  # журнал и итоги завтра — из уже скачанных кэфов
                    from . import journal
                    digest.save_on_demand(journal.connect(), analyses, picks, expresses)
                except Exception as e:
                    print(f"save: {e}")
            return
        if text.startswith("/books"):
            from . import journal
            rep = journal.render_books(journal.book_report(journal.connect()))
            self.send(chat, "<pre>" + rep.replace("&", "&amp;").replace("<", "&lt;") + "</pre>")
            return
        if text.startswith("/credits"):
            self.send(chat, self._credits_line().strip() or "Ключ The Odds API не задан.")
            return
        if text.startswith("/express"):
            self.send(chat, "Экспресс с максимальным шансом захода — откуда брать матчи?",
                      self.express_keyboard())
            return
        if text.startswith(("/start", "/help", "/leagues")):
            self.send(chat, HELP, self.leagues_keyboard())
            return
        if text.startswith("/match"):
            text = text[len("/match"):]
        parsed = parse_match_text(text)
        if not parsed:
            self.send(chat, "Не понял. Напиши матч так: <code>Arsenal - Chelsea</code> "
                            "или выбери турнир:", self.leagues_keyboard())
            return
        home, away, code = parsed
        if code == "NBA":
            from .basketball_service import render as brender
            g = self.basketball.find(home, away)
            if g is None:
                self.send(chat, "Не нашёл такой матч NBA в ближайшие 3 дня.", self.back("bl"))
                return
            self.send(chat, f"Считаю {g.home} — {g.away}… (первый раз до минуты)")
            self.send(chat, brender(self._basketball_analyze(g)), self.back("bl", "⬅️ Матчи NBA"))
            return
        if code == "NHL":
            from .hockey_service import render
            g = self.hockey.find(home, away)
            if g is None:
                self.send(chat, "Не нашёл такой матч NHL в ближайшие 3 дня.")
                return
            self.send(chat, f"Считаю {g.home} — {g.away}…")
            self.send(chat, render(self._hockey_analyze(g, chat)), self.back("hl", "⬅️ Матчи NHL"))
            return
        self.send(chat, f"Считаю {home} — {away}…")
        d = self.service.analyze(code, home, away, with_props=True)
        self._send_card(chat, d, self.back("menu", "🏠 Меню"))

    def _sandbox(self, chat: int, text: str) -> None:
        """Кнопка мини-аппа; владелец (первый ID) пускает других: /sbadd 123 Имя."""
        from . import sandbox as sb
        url = os.environ.get("FOOTY_MINIAPP_URL", "")
        db = sb.connect()
        m = re.match(r"^\s*/(sbadd|sbdel)\w*(?:@\w+)?\s+(-?\d+)\s*(.*)$", text, re.I)
        if m:
            if sb.env_ids()[:1] != [chat]:
                self.send(chat, "Пускать в песочницу может только владелец бота.")
                return
            if m.group(1).lower() == "sbadd":
                sb.grant(db, int(m.group(2)), m.group(3).strip())
                self.send(chat, f"🎰 Пустил в песочницу: <code>{m.group(2)}</code>. Пусть напишет боту "
                                "/app — остальной бот ему по-прежнему закрыт.")
            else:
                sb.revoke(db, int(m.group(2)))
                self.send(chat, f"Убрал из песочницы: <code>{m.group(2)}</code>.")
            return
        if not url:
            self.send(chat, "Мини-апп ещё не подключён: нет FOOTY_MINIAPP_URL в .env.")
            return
        acc = sb.account(db, chat)
        self.send(chat, f"🎰 <b>Песочница</b> — ставки виртуальными монетами по линии Пари "
                        f"на наши матчи (футбол, НХЛ, НБА). На счёте: {acc['balance']:,.0f}."
                        .replace(",", " ") + "\nClaude 🤖 играет там же — сравним в рейтинге.",
                  [[{"text": "🎰 Открыть песочницу", "web_app": {"url": url}}]])

    def _send_card(self, chat: int, d: dict, back: list) -> None:
        """Короткая карточка прогноза; полный разбор — по кнопке (последний матч чата)."""
        from .cards import match_card, card_picks
        self.last[chat] = d
        if "tips" not in d:
            try:   # мнение проверенных каперов (BetBuddyRank, кэш 1 час)
                d["tips"] = self.service.tips_for(d["home"], d["away"])
            except Exception as e:
                print(f"tips: {e}")
        try:   # прогнозы каперов, присланные вручную (/tip)
            from . import manual_tips, picks as _pk
            d["manual_tips"] = manual_tips.for_match(_pk.connect(), d["home"], d["away"],
                                                     d.get("kickoff", ""))
        except Exception as e:
            print(f"manual tips: {e}")
        try:   # архив советов: проверим по итогу матча
            from . import picks
            cp = card_picks(d)
            picks.record_card(picks.connect(), d, cp["picks"] + cp["combos"])
        except Exception as e:
            print(f"picks: {e}")
        try:   # флаги мотивации — в архив, разбор сравнит заход с флагом и без
            from . import motivation, picks
            motivation.record(picks.connect(), d, motivation.flags(d))
        except Exception as e:
            print(f"motivation: {e}")
        try:   # после игры пришлём «📋 Итог матча»: что советовали и что зашло
            from . import match_recap, picks
            match_recap.remember(picks.connect(), chat, "football", d.get("home", ""),
                                 d.get("away", ""), d.get("kickoff", ""),
                                 match_recap.football_items(d))
        except Exception as e:
            print(f"recap: {e}")
        self.last_back[chat] = back
        self.send(chat, match_card(d),
                  [[{"text": "📊 Подробный разбор", "callback_data": "full"}]] + back)

    def on_callback(self, chat: int, data: str) -> None:
        parts = data.split(":")
        if parts[0] == "full":
            d = self.last.get(chat)
            if d is None:
                self.send(chat, "Разбор устарел — открой матч ещё раз.", self.back("menu"))
            else:
                self.send(chat, format_text(d), [[{"text": "⬅️ К карточке", "callback_data": "card"}]]
                          + (self.last_back.get(chat) or self.back("menu", "🏠 Меню")))
            return
        if parts[0] == "card":
            from .cards import match_card
            d = self.last.get(chat)
            if d is None:
                self.send(chat, "Разбор устарел — открой матч ещё раз.", self.back("menu"))
            else:
                self.send(chat, match_card(d), [[{"text": "📊 Подробный разбор", "callback_data": "full"}]]
                          + (self.last_back.get(chat) or self.back("menu", "🏠 Меню")))
            return
        if parts[0] == "menu":
            self.send(chat, "Выбери турнир или напиши матч: <code>Arsenal - Chelsea</code>",
                      self.leagues_keyboard())
            return
        if parts[0] == "xm":
            self.send(chat, "Экспресс с максимальным шансом захода — откуда брать матчи?",
                      self.express_keyboard())
            return
        if parts[0] == "bl":
            from .basketball_service import MSK as BMSK
            from datetime import datetime
            games = self.basketball.upcoming(days=2)[:20]
            if not games:
                self.send(chat, "Ближайших матчей NBA нет (регулярный сезон стартует 20 октября).",
                          self.back("menu"))
                return
            buttons = [[{"text": datetime.fromisoformat(g.start.replace("Z", "+00:00"))
                         .astimezone(BMSK).strftime("%d.%m %H:%M") + f"  {g.home_abbr} — {g.away_abbr}",
                         "callback_data": f"bg:{g.id}"}] for g in games]
            self.send(chat, "Ближайшие матчи NBA (время МСК):", buttons + self.back("menu"))
            return
        if parts[0] == "bg" and len(parts) == 2:
            from .basketball_service import render as brender
            g = self.basketball.game(int(parts[1]))
            if g is None:
                self.send(chat, "Матч уже начался или не найден.", self.back("bl"))
                return
            self.send(chat, "Считаю модель NBA и составы… (первый раз до минуты)")
            self.send(chat, brender(self._basketball_analyze(g)), self.back("bl", "⬅️ Матчи NBA"))
            return
        if parts[0] == "hl":
            from .hockey_service import MSK
            from datetime import datetime
            games = self.hockey.upcoming(days=2)[:20]
            if not games:
                self.send(chat, "Ближайших матчей NHL нет.", self.back("menu"))
                return
            buttons = [[{"text": datetime.fromisoformat(g.start.replace("Z", "+00:00"))
                         .astimezone(MSK).strftime("%d.%m %H:%M") + f"  {g.home_abbr} — {g.away_abbr}",
                         "callback_data": f"hg:{g.id}"}] for g in games]
            self.send(chat, "Ближайшие матчи NHL (время МСК):", buttons + self.back("menu"))
            return
        if parts[0] == "hg" and len(parts) == 2:
            from .hockey_service import render
            g = self.hockey.game(int(parts[1]))
            if g is None:
                self.send(chat, "Матч уже начался или не найден.", self.back("hl"))
                return
            self.send(chat, "Считаю модель NHL… (первый раз до минуты)")
            self.send(chat, render(self._hockey_analyze(g, chat)), self.back("hl", "⬅️ Матчи NHL"))
            return
        if parts[0] == "c" and len(parts) == 2:
            fx = self.service.upcoming(parts[1], days=10)[:20]
            if not fx:
                self.send(chat, "Ближайших матчей нет.", self.leagues_keyboard())
                return
            buttons = [[{"text": f"{_fmt_kickoff(f.utc)[:11]}  {f.home} — {f.away}"[:60],
                         "callback_data": f"m:{f.competition}:{f.id}"}] for f in fx]
            self.send(chat, "Ближайшие матчи:", buttons + self.back("menu"))
        elif parts[0] == "x" and len(parts) in (3, 4):
            from . import express as ex
            from .service import EXPRESS_COMPS
            comps = EXPRESS_COMPS if parts[1] == "ALL" else (parts[1],)
            target = float(parts[3]) if len(parts) == 4 else None
            self.send(chat, "Собираю экспрессы… (до минуты)")
            variants, considered, n = self.service.express(
                comps, hours=float(parts[2]), target=target)
            self.send(chat, ex.render_text(variants, considered, n, target=target),
                      self.back("xm", "⬅️ Другой экспресс"))
        elif parts[0] == "m" and len(parts) == 3:
            f = self.service.fixture(parts[1], int(parts[2]), days=10)
            if f is None:
                self.send(chat, "Матч уже не в списке ближайших.", self.back(f"c:{parts[1]}"))
                return
            d = self.service.analyze_fixture(f, with_props=True)
            self._send_card(chat, d, self.back(f"c:{parts[1]}", "⬅️ К матчам"))
            try:  # ранний снимок для журнала и «движения линии» — бесплатно
                from datetime import datetime, timezone
                from . import journal
                db = journal.connect()
                journal._save_snapshot(db, d, f, datetime.now(timezone.utc))
                db.commit()
            except Exception as e:
                print(f"journal: {e}")

    # --------------------------------------------------------- цикл
    def poll_once(self, timeout: int = 30) -> int:
        data = self.api("getUpdates", {"offset": self.offset, "timeout": timeout,
                                       "allowed_updates": ["message", "callback_query"]})
        updates = data.get("result", [])
        for upd in updates:
            self.offset = max(self.offset, upd["update_id"] + 1)
            self.pool.submit(self.handle, upd)
        return len(updates)

    def run(self) -> None:
        print("footy bot запущен (Ctrl+C — стоп)")
        url = os.environ.get("FOOTY_MINIAPP_URL", "")
        if url:   # кнопка «Песочница» слева от поля ввода во всех чатах с ботом
            try:
                self.api("setChatMenuButton", {"menu_button": {
                    "type": "web_app", "text": "🎰 Песочница", "web_app": {"url": url}}})
            except Exception as e:
                print(f"menu button: {e}")
        while True:
            try:
                self.poll_once()
            except KeyboardInterrupt:
                break
            except Exception as e:  # сеть моргнула — ждём и продолжаем
                print(f"poll error: {e}")
                time.sleep(5)


def run_bot(service: Optional[FootyService] = None) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise RuntimeError("Нет TELEGRAM_BOT_TOKEN: создай бота у @BotFather и "
                           "впиши токен в .env")
    allowed = {int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
               .replace(" ", "").split(",") if x}
    Bot(service or FootyService(), _http_api(token), allowed).run()
