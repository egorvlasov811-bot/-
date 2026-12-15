"""Мини-апп бота: песочница ставок (`python -m footy miniapp`) на 127.0.0.1:8060.

Наружу — через Caddy (HTTPS), Telegram открывает его кнопкой в боте. Каждый
запрос к /api несёт initData Telegram в заголовке `Authorization: tma <...>`:
подпись проверяем токеном бота (HMAC, как в документации Telegram Mini Apps),
пускаем только ID из FOOTY_SANDBOX_IDS / TELEGRAM_ALLOWED_IDS и sb_access.

Фоном раз в SETTLE_EVERY секунд: расчёт сыгранных ставок (+ сообщение в
Telegram, чем закончилась ставка) и автоставки счёта Claude.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, parse_qsl, urlparse

from . import sandbox as sb

STATIC = os.path.join(os.path.dirname(__file__), "static", "sandbox.html")
MAX_AGE = 24 * 3600
SETTLE_EVERY = 600


def check_init_data(init_data: str, token: str, now: Optional[float] = None,
                    max_age: float = MAX_AGE) -> Optional[dict]:
    """Пользователь Telegram из initData, если подпись верна и не устарела; иначе None."""
    if not init_data or not token:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not got or not hmac.compare_digest(want, got):
        return None
    try:
        age = (now or time.time()) - int(pairs.get("auth_date", "0"))
        user = json.loads(pairs.get("user", "{}"))
    except ValueError:
        return None
    if age > max_age or not user.get("id"):
        return None
    return user


def _name(user: dict) -> str:
    n = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)
    return n or user.get("username") or str(user.get("id"))


class App:
    def __init__(self, token: str, db_path: Optional[str] = None, catalog=None,
                 notify=None):
        self.token = token
        self.db_path = db_path
        self.cat = catalog or sb.Catalog()
        self.notify = notify
        self._local = threading.local()

    @property
    def db(self):
        if not hasattr(self._local, "db"):
            self._local.db = sb.connect(self.db_path)
        return self._local.db

    def owner(self) -> Optional[int]:
        ids = sb.env_ids()
        return ids[0] if ids else None

    # --------------------------------------------------------- маршруты
    def route(self, method: str, path: str, q: dict, body: dict, user: dict):
        uid = int(user["id"])
        db = self.db
        if path == "/api/me":
            acc = sb.account(db, uid, _name(user))
            return {"uid": uid, "name": acc["name"], "balance": acc["balance"],
                    "start": sb.START, "stats": sb.stats(db, uid),
                    "owner": uid == self.owner()}
        if path == "/api/events":
            evs = sorted(self.cat.events().values(), key=lambda e: (e["start_dt"], e["league"]))
            sport = q.get("sport")
            adv = self._advice()
            return [{**sb.public(e), "advice": adv.get(e["id"], [])}
                    for e in evs if not sport or e["sport"] == sport]
        if path == "/api/event":
            ev = self.cat.event(q.get("id", ""), full=True)
            if ev is None:
                return {"error": "Матч уже начался или снят с линии"}, 404
            return {**sb.public(ev, with_markets=True), "advice": self._advice().get(ev["id"], [])}
        if path == "/api/bets":
            who = int(q["uid"]) if q.get("uid") not in (None, "") else uid
            return sb.bets(db, who, q.get("status"))
        if path == "/api/leaders":
            return sb.leaders(db)
        if path == "/api/bet" and method == "POST":
            sb.account(db, uid, _name(user))
            try:
                return sb.place(db, self.cat, uid, body.get("legs") or [], body.get("stake"),
                                bool(body.get("accept_changes")))
            except sb.BetError as e:
                return {"error": str(e), "changed": e.changed}, 409
        if path == "/api/bets_many" and method == "POST":   # одинары: каждый исход отдельно
            sb.account(db, uid, _name(user))
            done, errors = [], []
            for leg in body.get("legs") or []:
                try:
                    done.append(sb.place(db, self.cat, uid, [leg], body.get("stake"),
                                         bool(body.get("accept_changes"))))
                except sb.BetError as e:
                    errors.append({"leg": leg, "error": str(e), "changed": e.changed})
            return {"placed": done, "errors": errors,
                    "balance": sb.account(db, uid)["balance"]}
        if path == "/api/reset" and method == "POST":
            return sb.reset(db, uid)
        if path == "/api/grant" and method == "POST" and uid == self.owner():
            sb.grant(db, int(body["uid"]), body.get("name", ""))
            return {"ok": True}
        return {"error": "not found"}, 404

    def _advice(self) -> dict:
        try:
            return sb.advice(self.db, self.cat)
        except Exception:
            traceback.print_exc()
            return {}

    # --------------------------------------------------------- фон
    def tick(self) -> None:
        db = sb.connect(self.db_path)
        try:
            closed = sb.settle(db)
        except Exception as e:
            traceback.print_exc()
            closed = []
        for b in closed:
            if self.notify and b["uid"] != sb.CLAUDE and b.get("era", 0) == 0:
                mark = {"won": "✅ Выиграла", "lost": "❌ Проиграла", "void": "↩️ Возврат"}[b["status"]]
                bal = sb.account(db, b["uid"])["balance"]
                try:
                    self.notify(b["uid"], f"🎰 Песочница: ставка №{b['id']} — {mark}\n"
                                          f"{b['stake']:g} × {b['price']:g} → {b['payout'] or 0:g}. "
                                          f"Счёт: {bal:,.0f}".replace(",", " "))
                except Exception as e:
                    print(f"notify {b['uid']}: {e}")
        try:
            sb.autobet(db, self.cat)
        except Exception:
            traceback.print_exc()
        db.close()

    def loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:
                traceback.print_exc()
            time.sleep(SETTLE_EVERY)


def make_handler(app: App):
    with open(STATIC, "rb") as f:
        page_cache = {"t": os.path.getmtime(STATIC), "b": f.read()}
    dev = bool(os.environ.get("FOOTY_SANDBOX_DEV"))   # локальный режим без Telegram

    class Handler(BaseHTTPRequestHandler):
        server_version = "footy-sandbox/1.0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _page(self) -> None:
            if os.path.getmtime(STATIC) != page_cache["t"]:
                with open(STATIC, "rb") as f:
                    page_cache.update(t=os.path.getmtime(STATIC), b=f.read())
            self._send(200, page_cache["b"], "text/html; charset=utf-8")

        def _dev_user(self) -> Optional[dict]:
            """Локальный режим: только с этого же хоста, пользователь — владелец."""
            if not dev or self.client_address[0] not in ("127.0.0.1", "::1", "localhost"):
                return None
            owner = app.owner()
            return {"id": owner} if owner else None

        def _handle(self, method: str) -> None:
            url = urlparse(self.path)
            if method == "GET" and url.path in ("/", "/index.html"):
                return self._page()
            if not url.path.startswith("/api/"):
                return self._json({"error": "not found"}, 404)
            user = self._dev_user()
            if user is None:
                auth = self.headers.get("Authorization", "")
                user = check_init_data(auth[4:] if auth.startswith("tma ") else "", app.token)
            if user is None:
                return self._json({"error": "Открой песочницу кнопкой в боте"}, 401)
            if not sb.allowed(app.db, int(user["id"])):
                return self._json({"error": "Нет доступа", "uid": user["id"]}, 403)
            body = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                if n > 64 * 1024:
                    return self._json({"error": "слишком большой запрос"}, 413)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return self._json({"error": "bad json"}, 400)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                res = app.route(method, url.path, q, body, user)
            except (KeyError, ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                traceback.print_exc()
                return self._json({"error": f"{type(e).__name__}: {e}"}, 502)
            if isinstance(res, tuple):
                return self._json(res[0], res[1])
            self._json(res)

        def do_GET(self):  # noqa: N802
            self._handle("GET")

        def do_POST(self):  # noqa: N802
            self._handle("POST")

    return Handler


def serve(host: str = "127.0.0.1", port: int = 8060) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token and not os.environ.get("FOOTY_SANDBOX_DEV"):
        raise RuntimeError("Нет TELEGRAM_BOT_TOKEN — без него не проверить вход из Telegram")
    from .tgbot import _http_api
    api = _http_api(token)
    notify = lambda uid, text: api("sendMessage", {"chat_id": uid, "text": text})
    app = App(token, notify=notify)
    threading.Thread(target=app.loop, daemon=True).start()
    srv = ThreadingHTTPServer((host, port), make_handler(app))
    print(f"песочница: http://{host}:{port}")
    srv.serve_forever()
