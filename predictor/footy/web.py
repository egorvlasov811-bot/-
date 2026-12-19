"""Локальный веб-интерфейс: `python -m footy serve` -> http://127.0.0.1:8050

Без внешних зависимостей (http.server). API:
  GET /api/competitions
  GET /api/upcoming?c=PL&days=7
  GET /api/match?c=PL&id=<fixture_id>
  GET /api/predict?c=PL&home=Arsenal&away=Chelsea
  GET /api/picks-history?days=30&sport=nhl&status=all&limit=20
"""

from __future__ import annotations

import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, urlparse

from .service import FootyService, fixture_dict

STATIC = os.path.join(os.path.dirname(__file__), "static", "index.html")
DASHBOARD = os.path.join(os.path.dirname(__file__), "static", "dashboard.html")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _refresh_line() -> dict:
    """Лёгкое обновление линий НХЛ/НБА по нажатию кнопки: только ближайшие
    12 часов и только основные рынки (ML/totals/spreads), без периодных/ИТБ
    (--light: без per-event запросов доп. рынков). Полный снимок — только
    по расписанию: фикс 21:00 МСК + динамик за 1–3 ч до матча.
    Ручной клик всегда тянет ЖИВУЮ линию: FOOTY_ODDS_CACHE_TTL=0 обходит
    дисковый кэш The Odds API (кэши бесплатных NHL/ESPN остаются)."""
    import subprocess
    import sys
    from datetime import datetime, timezone
    env = {**os.environ, "FOOTY_ODDS_CACHE_TTL": "0"}
    runs = []
    for journal in ("nhl-journal", "nba-journal"):
        try:
            p = subprocess.run([sys.executable, "-m", "footy", journal, "run",
                                "--snapshot", "--window", "12", "--light"],
                               cwd=ROOT, env=env, capture_output=True, text=True,
                               timeout=300)
            tail = (p.stdout + "\n" + p.stderr).strip()[-600:]
            runs.append({"cmd": journal, "code": p.returncode, "tail": tail})
        except Exception as e:      # таймаут и т.п.
            runs.append({"cmd": journal, "code": -1, "tail": f"{type(e).__name__}: {e}"})
    return {"runs": runs,
            "ok": all(r["code"] == 0 for r in runs),
            "refreshed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def make_handler(service: FootyService):
    class Handler(BaseHTTPRequestHandler):
        server_version = "footy/1.0"

        def log_message(self, fmt, *args):  # тише в консоли
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path in ("/", "/index.html"):
                    with open(STATIC, "rb") as f:
                        self._send(200, f.read(), "text/html; charset=utf-8")
                elif url.path in ("/dashboard", "/dashboard.html"):
                    with open(DASHBOARD, "rb") as f:
                        self._send(200, f.read(), "text/html; charset=utf-8")
                elif url.path == "/api/dashboard":
                    from . import dashboard
                    self._json(dashboard.collect(q.get("db") or None))
                elif url.path == "/api/picks-history":
                    from . import dashboard
                    self._json(dashboard.picks_history(
                        q.get("db") or None, days=int(q.get("days", 30)),
                        sport=q.get("sport") or None,
                        status=q.get("status") or None,
                        limit=int(q.get("limit", 20))))
                elif url.path == "/api/shadow-report":
                    from . import journal, real_bets as rb
                    self._json(rb.shadow_report(
                        journal.connect(q.get("db") or None),
                        days=int(q.get("days", 7))))
                elif url.path == "/api/preliminary":
                    from . import preliminary_picks as pp
                    hb = q.get("hours_before")
                    self._json({"picks": pp.collect_picks(
                        pp.connect(q.get("db") or None),
                        sport=q.get("sport") or None,
                        min_prob=float(q.get("min_prob", pp.MIN_PROB)),
                        hours_before=float(hb) if hb else None)})
                elif url.path == "/api/itb-reference":
                    from . import itb_reference as ir
                    self._json({"matches": ir.collect(
                        ir.pp.connect(q.get("db") or None),
                        sport=q.get("sport") or "all",
                        value_only=q.get("value_only") == "1")})
                elif url.path == "/api/refresh-line":
                    # лёгкое ручное обновление (кнопка на дашборде): 12 ч,
                    # только ML/totals/spreads. ВНЕШНИЕ ЗАПРОСЫ: The Odds API
                    # (3 кредита на вид спорта) + линия Пари — клик ~6 кредитов.
                    self._json(_refresh_line())
                elif url.path == "/api/competitions":
                    self._json(service.competitions())
                elif url.path == "/api/upcoming":
                    fx = service.upcoming(q.get("c", "CL"), int(q.get("days", 7)))
                    self._json([fixture_dict(f) for f in fx])
                elif url.path == "/api/match":
                    c = q.get("c", "CL")
                    f = service.fixture(c, int(q["id"]), int(q.get("days", 7)))
                    if f is None:
                        self._json({"error": "матч не найден"}, 404)
                    else:
                        self._json(service.analyze_fixture(f))
                elif url.path == "/api/express":
                    from . import express as ex
                    from .service import EXPRESS_COMPS
                    c = q.get("c", "ALL")
                    comps = EXPRESS_COMPS if c == "ALL" else (c,)
                    v, considered, n = service.express(
                        comps, hours=float(q.get("hours", 48)),
                        target=float(q["target"]) if q.get("target") else None)
                    self._json({"variants": ex.to_dict(v), "legs": considered,
                                "matches": n})
                elif url.path == "/api/predict":
                    self._json(service.analyze(q.get("c", "PL"), q["home"], q["away"]))
                else:
                    self._json({"error": "not found"}, 404)
            except (KeyError, ValueError, LookupError) as e:
                self._json({"error": str(e)}, 400)
            except Exception as e:  # сеть/лимиты API
                traceback.print_exc()
                self._json({"error": f"{type(e).__name__}: {e}"}, 502)

    return Handler


def serve(host: str = "127.0.0.1", port: int = 8050,
          service: Optional[FootyService] = None) -> None:
    service = service or FootyService()
    httpd = ThreadingHTTPServer((host, port), make_handler(service))
    print(f"footy web: http://{host}:{port}  (Ctrl+C — стоп)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
