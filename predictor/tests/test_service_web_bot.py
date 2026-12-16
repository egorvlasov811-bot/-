import json
import threading
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer

from footy import euro
from footy.backtest import HistMatch
from footy.data import history
from footy.service import FootyService, format_text
from footy.tgbot import Bot, parse_match_text
from footy.web import make_handler

TODAY = date(2026, 10, 16)


class FakeProvider:
    """Мини-football-data: один матч ПЛ и история ЛЧ."""

    def competition_matches(self, competition, date_from=None, date_to=None, **kw):
        if competition == "PL":
            return [{"id": 1, "home": "Arsenal FC", "away": "Chelsea FC",
                     "home_id": 57, "away_id": 61,
                     "utcDate": "2026-10-18T14:00:00Z", "status": "TIMED"},
                    {"id": 2, "home": "X", "away": "Y", "utcDate": "2026-10-10",
                     "status": "FINISHED"}]
        return []

    def team_form(self, team, last=8, competition=None):
        raise LookupError("нет формы")

    def _get(self, path, params=None):
        if path.endswith("/teams"):
            return {"teams": [{"name": "Big FC", "area": {"name": "England"}},
                              {"name": "Small FC", "area": {"name": "Azerbaijan"}}]}
        ms = []
        for i in range(10):
            ms.append({"status": "FINISHED", "utcDate": f"2025-10-{i + 1:02d}T20:00:00Z",
                       "homeTeam": {"name": "Big FC"}, "awayTeam": {"name": "Small FC"},
                       "score": {"fullTime": {"home": 3, "away": 0}}})
        return {"matches": ms}


def _write_hist(d):
    header = "Date,HomeTeam,AwayTeam,FTHG,FTAG,B365H,B365D,B365A\n"
    rows = []
    for i in range(40):
        h, a = ("Arsenal", "Chelsea") if i % 2 else ("Chelsea", "Arsenal")
        hg, ag = (2, 0) if h == "Arsenal" else (0, 1)
        rows.append(f"{1 + i % 28:02d}/{1 + i // 28:02d}/26,{h},{a},{hg},{ag},2,3.3,4\n")
    with open(d / "E0_2627.csv", "w") as f:
        f.write(header + "".join(rows))


def _service(tmp_path):
    _write_hist(tmp_path)
    return FootyService(FakeProvider(), odds_provider=None, hist_dir=str(tmp_path),
                        auto_download=False, today=lambda: TODAY)


def test_upcoming_filters_finished(tmp_path):
    fx = _service(tmp_path).upcoming("PL")
    assert [f.id for f in fx] == [1]


def test_analyze_uses_ratings_and_fuzzy_names(tmp_path):
    s = _service(tmp_path)
    d = s.analyze_fixture(s.fixture("PL", 1))
    assert d["sources"]["ratings"] and d["sources"]["ratings_known"]["home"]
    assert d["1x2"]["home"] > d["1x2"]["away"]  # Arsenal всегда выигрывал
    assert "Арсенал" in format_text(d)


def test_euro_model_unknown_country_is_weak():
    ms, country = euro.fetch_cl_history(FakeProvider(), [2025])
    m = euro.EuroModel(ms, country, ref_date="2026-01-01")
    lh, la = m.expected_goals("Big FC", "Small FC")
    assert lh > la
    lh2, la2 = m.expected_goals("Big FC", "Nobody United")
    assert lh2 > la2


def test_history_seasons_and_download(tmp_path):
    assert history.recent_seasons(2, TODAY) == ["2526", "2627"]
    assert history.league("E0").code == "PL"
    got = []

    def fake_get(url):
        got.append(url)
        return b"Div,Date,HomeTeam\n"
    paths = history.download("PL", ["2526"], str(tmp_path), today=TODAY, get=fake_get)
    assert got == [f"{history.BASE_URL}/2526/E0.csv"] and len(paths) == 1
    history.download("PL", ["2526"], str(tmp_path), today=TODAY, get=fake_get)
    assert len(got) == 1  # прошлый сезон не перекачивается


def test_web_api(tmp_path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(_service(tmp_path)))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        up = json.load(urllib.request.urlopen(base + "/api/upcoming?c=PL"))
        assert up[0]["home"] == "Arsenal FC"
        d = json.load(urllib.request.urlopen(base + "/api/match?c=PL&id=1"))
        assert d["fixture_id"] == 1
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "footy" in html
    finally:
        httpd.shutdown()


def test_parse_match_text():
    assert parse_match_text("Arsenal - Chelsea") == ("Arsenal", "Chelsea", "PL")
    assert parse_match_text("Real Madrid vs Barcelona PD") == ("Real Madrid", "Barcelona", "PD")
    assert parse_match_text("Bodo - Glimt") == ("Bodo", "Glimt", "PL")
    assert parse_match_text("привет") is None


def test_bot_flow(tmp_path, monkeypatch):
    # tips_service.collect ходит в football-data.org реальным провайдером,
    # injuries — в FPL: мокаем, тест остаётся офлайн
    from footy import tips_service
    monkeypatch.setattr(tips_service, "collect", lambda *a, **k: ([], {}))
    monkeypatch.setattr(FootyService, "injuries",
                        lambda self: (_ for _ in ()).throw(RuntimeError("offline")))
    sent = []
    bot = Bot(_service(tmp_path), lambda m, p: sent.append((m, p)) or {"ok": True})
    bot.handle({"callback_query": {"id": "1", "from": {"id": 5},
                                   "message": {"chat": {"id": 9}}, "data": "c:PL"}})
    kb = sent[-1][1]["reply_markup"]["inline_keyboard"]
    assert kb[0][0]["callback_data"] == "m:PL:1"
    bot.handle({"callback_query": {"id": "2", "from": {"id": 5},
                                   "message": {"chat": {"id": 9}}, "data": "m:PL:1"}})
    assert "Арсенал" in sent[-1][1]["text"] and "Подробный разбор" in str(sent[-1])
    bot.handle({"callback_query": {"id": "3", "from": {"id": 5},
                                   "message": {"chat": {"id": 9}}, "data": "full"}})
    assert "📊 <b>Исход</b>" in sent[-1][1]["text"]         # полный разбор


def test_bot_private(tmp_path):
    sent = []
    bot = Bot(_service(tmp_path), lambda m, p: sent.append((m, p)) or {"ok": True},
              allowed={1})
    bot.handle({"message": {"chat": {"id": 2}, "from": {"id": 2}, "text": "/start"}})
    assert sent[-1][1]["text"].startswith("Бот приватный.") and "2" in sent[-1][1]["text"]


def test_analyze_with_confirmed_lineups(tmp_path):
    from datetime import datetime, timezone
    from footy.data.lineups import Regular, SideLineup

    class Src:
        def __init__(self):
            self.ready = False

        def for_match(self, home, away, kickoff):
            if not self.ready:
                return None
            return {"home": SideLineup("Arsenal", ["x"], known=True,
                                       missing=[Regular("Saka", 1, 0.3)]),
                    "away": SideLineup("Chelsea", ["y"], known=True)}

    now = [datetime(2026, 10, 18, 12, 30, tzinfo=timezone.utc).timestamp()]
    _write_hist(tmp_path)
    s = FootyService(FakeProvider(), odds_provider=None, hist_dir=str(tmp_path),
                     auto_download=False, today=lambda: TODAY, clock=lambda: now[0])
    s.injuries = lambda: (_ for _ in ()).throw(RuntimeError("offline"))
    src = s._lineup_source = Src()
    fx = s.fixture("PL", 1)
    d = s.analyze_fixture(fx)               # за 90 мин — ждём составы
    assert d["lineups"] == {"pending": True} and "ещё не объявлены" in format_text(d)
    base = d["model_lambda"]["home"]
    now[0] += 30 * 60
    src.ready = True
    d = s.analyze_fixture(fx)               # кэш «ждём составы» живёт 5 мин
    assert d["lineups"]["confirmed"] and "_sides" not in d["lineups"]
    assert abs(d["model_lambda"]["home"] - base * 0.85) < 0.01
    assert "нет в старте Saka (30% атаки)" in format_text(d)
    json.dumps(d)                            # веб отдаёт как JSON


def test_bot_buttons_edit_same_message(tmp_path):
    sent = []
    bot = Bot(_service(tmp_path), lambda m, p: sent.append((m, p)) or {"ok": True})
    q = lambda i, data: {"callback_query": {"id": i, "from": {"id": 5}, "data": data,
                                            "message": {"chat": {"id": 9}, "message_id": 77}}}
    bot.handle(q("1", "c:PL"))
    assert sent[-1][0] == "editMessageText" and sent[-1][1]["message_id"] == 77
    bot.handle(q("2", "m:PL:1"))
    bot.handle(q("3", "full"))
    assert sent[-1][0] == "editMessageText" and "К карточке" in str(sent[-1][1]["reply_markup"])
    bot.handle(q("4", "card"))
    assert sent[-1][0] == "editMessageText" and "Подробный разбор" in str(sent[-1][1]["reply_markup"])
    assert not [m for m, _ in sent if m == "sendMessage"]          # без флуда
    bot.handle({"message": {"chat": {"id": 9}, "from": {"id": 5}, "text": "/start"}})
    assert sent[-1][0] == "sendMessage"                             # на текст — новое сообщение
    assert "🇮🇹 Серия А" in str(sent[-1][1]["reply_markup"])
