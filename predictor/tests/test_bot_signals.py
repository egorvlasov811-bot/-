"""Синхронизация рассылки с карточками (коридор/де-байас/стоп-лист/лотереи),
КХЛ-каркас, lag-уведомления /subscribe и команды бота /signals /subscribe /stats."""
import sqlite3
import types
from datetime import datetime, timedelta, timezone

from footy import (cli, daily_alerts, hockey_journal as hj, journal,
                   pari_lag, real_bets as rb, signal_notify as sn,
                   snapshot_scheduler as ss, value_bets as vb)
from footy.data.oddsapi import EventOdds
from footy.data.rubk import parse_us
from footy.teams import match_pair, translit

NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


def _row(**kw):
    r = {"league": "NHL", "start": (NOW + timedelta(hours=2)).isoformat(),
         "home": "H", "away": "A", "market": "ml", "side": "home", "point": "",
         "prob": 0.65, "odds": 1.6, "ru": 1.6, "ev": 0.65 * 1.6 - 1,
         "stake_pct": 0.005}
    r.update(kw)
    return r


def test_card_filter_corridor_debias_stoplist_lottery(tmp_path):
    db = hj.connect(str(tmp_path / "f.db"))
    rows = [
        _row(),                                        # 1.6, EV+4% — проходит
        _row(prob=0.85, odds=1.3, ru=1.3, ev=0.85 * 1.3 - 1),   # де-байас −3 п.п.
        _row(prob=0.82, odds=1.22, ru=1.22, ev=0.82 * 1.22 - 1),  # после де-байаса EV<1%
        _row(odds=5.6, ru=5.6, prob=0.185, ev=0.185 * 5.6 - 1),  # лотерея ≥2.00
        _row(odds=1.85, ru=1.85, ev=0.65 * 1.85 - 1),            # вне коридора → лотерея
        _row(market="spreads", point="-1.5", ev=0.05),           # минусовая фора — стоп
        _row(ru=None, odds=1.6),                                 # без Пари — цена best
    ]
    passed, lottery, gated = vb.apply_card_filter(db, rows)
    assert gated == []                               # reliability-гейт не активен
    assert len(passed) == 3                          # 1, 2 (де-байас), 7
    assert passed[1]["prob"] == 0.82                 # 0.85 − 0.03
    assert abs(passed[1]["ev"] - (0.82 * 1.3 - 1)) < 1e-9
    assert {r["odds"] for r in lottery} == {5.6, 1.85}
    assert all(r["market"] != "spreads" for r in passed + lottery)


def test_card_filter_star_out_stop(tmp_path):
    from footy import hockey_factors as hf
    db = hf.connect(str(tmp_path / "f.db"))
    hf.add_injury(db, "H", "Star Player", status="out", star=True)
    passed, lottery, gated = vb.apply_card_filter(db, [_row()])
    assert passed == [] and lottery == [] and gated == []


def test_khl_not_auto_staked(tmp_path):
    from footy import picks
    db = picks.connect(str(tmp_path / "k.db"))
    rows = [_row(league="KHL", home="СКА", away="ЦСКА")]
    assert vb.place_today(db, rows=rows, now=NOW) == 0


def test_daily_alerts_khl_and_lottery_blocks():
    text = daily_alerts.render([_row(league="KHL", home="СКА", away="ЦСКА")],
                               lottery=[_row(odds=5.6, ru=5.6, prob=0.185,
                                             ev=0.185 * 5.6 - 1)])
    assert "🏒 *КХЛ*" in text
    assert "⚠️ *Лотереи (не для банка):*" in text and "5.60" in text


# ---------------------------------------------------------------- КХЛ-каркас
def test_khl_schema_and_graceful_snapshot(tmp_path, capsys):
    db = hj.connect(str(tmp_path / "khl.db"))
    cols = {r[1] for r in db.execute("PRAGMA table_info(khl_snapshots)")}
    assert {"taken_at", "game_id", "home", "away", "start", "f_home"} <= cols
    cols = {r[1] for r in db.execute("PRAGMA table_info(khl_lines)")}
    assert {"fair", "best", "ru"} <= cols

    class Boom:
        def events(self, *a, **k):
            raise RuntimeError("404 no coverage")

    assert hj.snapshot_khl(Boom(), db, now=NOW) == 0
    assert "снимок пропущен" in capsys.readouterr().out

    class Empty:
        def events(self, *a, **k):
            return []

    assert hj.snapshot_khl(Empty(), db, now=NOW) == 0


def test_khl_snapshot_writes_lines_with_ru(tmp_path):
    db = hj.connect(str(tmp_path / "khl.db"))
    e = EventOdds("SKA St. Petersburg", "CSKA Moscow",
                  (NOW + timedelta(hours=2)).isoformat(),
                  odds={"ml": {"home": 1.5, "away": 2.7}},
                  per_book={"pinnacle": {"ml": {"home": 1.45, "away": 2.75}}},
                  event_id="abc123")

    class Provider:
        def events(self, sport, markets=""):
            assert sport == "icehockey_khl"
            return [e]

    class Ru:
        def us_prices(self, sport, home, away, start):
            assert sport == "khl"
            return {"pari": {"ml": {"home": 1.5, "away": 2.6}}}

    assert hj.snapshot_khl(Provider(), db, now=NOW, rubooks=Ru()) == 1
    r = db.execute("SELECT * FROM khl_lines WHERE market='ml' AND side='home'").fetchone()
    assert r["ru"] == 1.5 and 0 < r["fair"] < 1
    s = db.execute("SELECT * FROM khl_snapshots").fetchone()
    assert s["m_home"] is None and s["home"] == "SKA St. Petersburg"


def test_rubk_parse_us_khl_branch():
    data = {
        "sports": [{"id": 13283, "parentId": 2, "name": "Чемпионат КХЛ"},
                   {"id": 999, "parentId": 2, "name": "Фонбет КХЛ. Специальные ставки"},
                   {"id": 555, "parentId": 2, "name": "НХЛ. Регулярный сезон"}],
        "events": [
            {"id": 1, "sportId": 13283, "level": 1, "place": "line", "kind": 1,
             "team1": "СКА", "team2": "ЦСКА", "startTime": 1800000000},
            {"id": 2, "sportId": 999, "level": 1, "place": "line", "kind": 1,
             "team1": "X", "team2": "Y", "startTime": 1800000000},
            {"id": 3, "sportId": 555, "level": 1, "place": "line", "kind": 1,
             "team1": "Boston Bruins", "team2": "Toronto Maple Leafs",
             "startTime": 1800000000}],
        "customFactors": [
            {"e": 1, "factors": [{"f": 7035, "v": 1.4}, {"f": 7036, "v": 2.9}]},
            {"e": 3, "factors": [{"f": 7035, "v": 1.8}, {"f": 7036, "v": 2.0}]}],
    }
    out = parse_us(data)
    assert len(out["khl"]) == 1 and out["khl"][0].home == "СКА"
    assert out["khl"][0].odds["ml"] == {"home": 1.4, "away": 2.9}
    assert len(out["hockey"]) == 1 and out["basketball"] == []


def test_khl_aliases_match_pair():
    pairs = {("SKA St. Petersburg", "CSKA Moscow"): "match",
             ("Ak Bars Kazan", "Avangard Omsk"): "match2"}
    assert match_pair(translit("СКА"), translit("ЦСКА"), pairs) == "match"
    assert match_pair(translit("Ак Барс"), translit("Авангард"), pairs) == "match2"


# ---------------------------------------------------------------- lag-сигналы
def _lag_db(path, gap_min=70, fair1=0.70, price=1.5):
    db = hj.connect(str(path))
    t0 = (NOW - timedelta(minutes=gap_min)).isoformat()
    start = (NOW + timedelta(hours=2)).isoformat()
    for sid, taken, fair in ((1, t0, 0.65), (2, NOW.isoformat(), fair1)):
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)", (sid, taken, 7, "Boston Bruins",
                                            "Toronto Maple Leafs", start))
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
                   "fair, best, ru) VALUES (?,?,?,?,?,?,?,?)",
                   (sid, 7, "totals", "over", "5.5", fair, 1.9, price))
    db.commit()
    db.close()
    return str(path)


def test_signals_filter_window_ev_corridor(tmp_path):
    path = _lag_db(tmp_path / "lag.db")
    sigs = sn.signals(path, now=NOW)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["game_id"] == 7 and s["gap_min"] == 70
    assert abs(s["ev"] - 0.05) < 1e-9
    # EV < 2% — нет сигнала
    path2 = _lag_db(tmp_path / "low.db", fair1=0.67)
    assert sn.signals(path2, now=NOW) == []
    # вне коридора — нет сигнала
    path3 = _lag_db(tmp_path / "hi.db", price=2.1)
    assert sn.signals(path3, now=NOW) == []
    # окно 30 мин (< 60) — нет сигнала
    path4 = _lag_db(tmp_path / "gap.db", gap_min=30)
    assert sn.signals(path4, now=NOW) == []


def test_render_signal_format(tmp_path):
    path = _lag_db(tmp_path / "lag.db")
    text = sn.render_signal(sn.signals(path, now=NOW)[0])
    assert text.startswith("⚡ [NHL] Бостон — Торонто: ТБ 5.5 @1.50 (Пари)")
    assert "Pinnacle 1.54→1.43 за 70м" in text
    assert "EV +5%" in text and "старт" in text and "МСК" in text


def test_subscribe_notify_dedup_and_filters(tmp_path):
    path = _lag_db(tmp_path / "lag.db")
    db = sn.connect(path)
    sn.subscribe(db, 42, "nhl", 2)
    sn.subscribe(db, 43, "nba", 2)     # другой спорт — не получит
    sn.subscribe(db, 44, "all", 5)     # EV 5% ≥ 5 — получит
    sent = []
    n = sn.notify(path, send=lambda c, t: sent.append((c, t)), now=NOW)
    assert n == 2 and {c for c, _ in sent} == {42, 44}
    assert "⚡ [NHL]" in sent[0][1]
    # дедуп: повторный прогон — тот же сигнал не шлётся
    assert sn.notify(path, send=lambda c, t: sent.append((c, t)), now=NOW) == 0
    # отписка
    assert sn.unsubscribe(db, 42) and not sn.unsubscribe(db, 42)


def test_scheduler_notifies_after_success(tmp_path, monkeypatch):
    path = _lag_db(tmp_path / "lag.db")
    db = sqlite3.connect(path)
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (3, ?, 9, 'H', 'A', ?)",
               (NOW.isoformat(), (NOW + timedelta(hours=2)).isoformat()))
    db.commit()
    db.close()
    calls = []
    monkeypatch.setattr(ss, "LOG", str(tmp_path / "dyn.log"))
    monkeypatch.setattr(ss.subprocess, "run",
                        lambda cmd, **kw: types.SimpleNamespace(
                            returncode=0, stdout="ок", stderr=""))
    monkeypatch.setattr(sn, "notify", lambda db_path=None, **kw: calls.append(db_path) or 0)
    rep = ss.run(path, now=NOW)
    assert rep["code"] == 0 and calls == [path]
    assert "lag-уведомлений" in (tmp_path / "dyn.log").read_text()


# ---------------------------------------------------------------- команды бота
def _bot(tmp_path, monkeypatch):
    from footy.tgbot import Bot
    path = str(tmp_path / "bot.db")
    orig = journal.connect
    monkeypatch.setattr(journal, "DEFAULT_DB", path)
    monkeypatch.setattr(journal, "connect", lambda p=None: orig(p or path))
    sent = []
    bot = Bot(types.SimpleNamespace(), lambda m, p: sent.append((m, p)) or {"ok": True})
    return bot, sent, path


def test_bot_subscribe_signals_stats(tmp_path, monkeypatch):
    bot, sent, path = _bot(tmp_path, monkeypatch)
    _lag_db(path)
    bot.on_text(1, "/subscribe nhl 2")
    assert "🔔 Подписка: lag-сигналы NHL, EV ≥2%" in sent[-1][1]["text"]
    db = sn.connect(path)
    assert tuple(db.execute("SELECT sport, min_ev FROM bot_subscriptions WHERE chat_id=1"
                            ).fetchone()) == ("nhl", 2.0)
    bot.on_text(1, "/subscribe tennis 2")
    assert "Спорт: nhl | nba | khl | all" in sent[-1][1]["text"]
    bot.on_text(1, "/subscribe nhl 4")
    assert "Минимальный EV: 1 | 2 | 3 | 5" in sent[-1][1]["text"]
    bot.on_text(1, "/signals")
    assert "⚡ [NHL]" in sent[-1][1]["text"] and "ТБ 5.5" in sent[-1][1]["text"]
    bot.on_text(1, "/subscribe off")
    assert "выключена" in sent[-1][1]["text"]
    bot.on_text(1, "/stats")
    assert "РЕАЛЬНЫЕ СТАВКИ (real_bets)" in sent[-1][1]["text"]


def test_bot_signals_empty(tmp_path, monkeypatch):
    bot, sent, path = _bot(tmp_path, monkeypatch)
    bot.on_text(1, "/signals")
    assert "Lag-сигналов за день нет" in sent[-1][1]["text"]


def test_real_bets_brief_significance(tmp_path):
    db = rb.connect(str(tmp_path / "rb.db"))
    day = NOW.date().isoformat()
    for i in range(31):
        rb.add_bet(db, date=day, sport="NHL", match=f"H{i} vs A{i}", market="totals",
                   side="over", point="5.5", stake_pct=0.005, odds=1.9, fair_prob=0.55,
                   actual_result="won" if i % 2 else "lost", now=NOW)
    rb.add_bet(db, date=day, sport="NBA", match="X vs Y", market="ml", side="home",
               point="", stake_pct=0.005, odds=1.7, fair_prob=0.6,
               actual_result="won", now=NOW)
    text = rb.render_brief(db, now=NOW)
    assert "За день: 32 ставок" in text
    assert "NHL totals 1.5–2.0: 31 ставок" in text and "значимо" in text
    assert "NBA ml 1.5–2.0" in text and "мало данных" in text
