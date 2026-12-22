"""Замкнутый цикл: evening-settle (grade + real_bets + needs_manual),
morning-report (winrate/CLV/топ-3), аппенд в daily_alerts, блок дашборда."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from footy import advice_journal as aj, cli, picks, real_bets as rb, settle_loop

NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)   # 09:00 МСК — утро авто-даты
YDAY = "2026-12-15"
KO = "2026-12-15T12:00:00+00:00"


class _FakeDT:
    """Фиксированные «сейчас» для путей без параметра now (дашборд)."""
    @staticmethod
    def now(tz=None):
        return NOW


def _seed(path, grade_results=None):
    """Советы вчера (paper): hockey won/lost + football pending; результат
    проставляет фейковый grade (сеть в тестах запрещена)."""
    db = aj.connect(path)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT,
      game_id INTEGER, home TEXT, away TEXT, start TEXT);
    CREATE TABLE IF NOT EXISTS nhl_results (game_id INTEGER PRIMARY KEY, hg INTEGER,
      ag INTEGER, last_period TEXT, p1 INTEGER, p2 INTEGER, p3 INTEGER,
      ml_home REAL, ml_away REAL);
    """)

    def tip(home, away, sport, bet, prob, price, result=None, close=None):
        cur = db.execute(
            "INSERT INTO picks (created_at, source, sport, home, away, bet, grp, "
            "prob, price, kickoff, result, close_price, status) "
            "VALUES (?, 'paper', ?, ?, ?, ?, 'totals', ?, ?, ?, ?, ?, 'PLAY')",
            (KO, sport, home, away, bet, prob, price, KO, result, close))
        return cur.lastrowid

    ids = {
        "won": tip("Boston Bruins", "Toronto Maple Leafs", "hockey", "ТБ 5.5",
                   0.60, 1.90, close=1.80),
        "lost_hi": tip("NY Rangers", "New Jersey Devils", "hockey", "Победа NY Rangers",
                       0.75, 1.40),
        "lost_lo": tip("Chicago Blackhawks", "Dallas Stars", "hockey", "ТБ 5.5",
                       0.52, 2.10),
        "won_edge": tip("Colorado Avalanche", "Minnesota Wild", "hockey", "ТБ 5.5",
                        0.62, 2.00),
        "manual": tip("Arsenal", "Chelsea", "football", "ТБ 2.5", 0.60, 1.80),
    }
    db.commit()
    aj.sync(db, NOW)

    def fake_grade(d, now=None):
        for key, res in (grade_results or {"won": 1, "lost_hi": 0, "lost_lo": 0,
                                           "won_edge": 1}).items():
            d.execute("UPDATE picks SET result=?, settled_at=? WHERE id=?",
                      (res, NOW.isoformat(), ids[key]))
        d.commit()
        aj.sync(d, now or NOW)
        return len(grade_results or {"won": 1, "lost_hi": 0, "lost_lo": 0, "won_edge": 1})

    return db, ids, fake_grade


def _real_bet(db):
    db.execute("INSERT INTO nhl_snapshots VALUES (1, ?, 7, 'Boston Bruins', "
               "'Toronto Maple Leafs', ?)", (KO, KO))
    db.execute("INSERT INTO nhl_results VALUES (7, 4, 2, 'REG', 1, 1, 2, 1.75, 2.10)")
    db.commit()
    return rb.add_bet(db, date=YDAY, sport="nhl",
                      match="Boston Bruins vs Toronto Maple Leafs", market="ml",
                      side="home", point="", stake_pct=0.005, odds=1.9, fair_prob=0.55)


def test_evening_settle_real_manual_and_risk_log(tmp_path, monkeypatch):
    path = str(tmp_path / "sl.db")
    db, ids, fake_grade = _seed(path)
    bid = _real_bet(db)
    monkeypatch.setattr(picks, "grade", fake_grade)
    rep = settle_loop.evening_settle(db, date=YDAY, now=NOW)
    assert rep["date"] == YDAY and rep["graded"] == 4
    assert rep["real_settled"] == [{"id": bid, "result": "won",
                                    "clv": pytest.approx(1.9 / 1.75 - 1)}]
    assert [m["id"] for m in rep["needs_manual"]] == [ids["manual"]]
    row = db.execute("SELECT status FROM betting_journal WHERE ref_id=?",
                     (ids["manual"],)).fetchone()
    assert row["status"] == "needs_manual"
    assert db.execute("SELECT COUNT(*) FROM daily_risk_log").fetchone()[0] > 0
    # идемпотентность: повторный прогон не пересчитывает реальные ставки
    rep2 = settle_loop.evening_settle(db, date=YDAY, now=NOW)
    assert rep2["real_settled"] == []
    r = db.execute("SELECT actual_result, clv FROM real_bets WHERE id=?", (bid,)).fetchone()
    assert r["actual_result"] == "won" and r["clv"] is not None


def test_evening_settle_refreshes_results_before_closing(tmp_path, monkeypatch):
    """Регрессия 18.12: settle сам обновляет nhl_results (не зависит от
    digest/bot/CLI) — иначе сыгранные матчи не закрывают реальные ставки."""
    from footy import hockey_journal as hj, basketball_journal as bj
    path = str(tmp_path / "sl.db")
    db, ids, fake_grade = _seed(path)
    db.execute("INSERT INTO nhl_snapshots VALUES (2, ?, 9, 'Boston Bruins', "
               "'Toronto Maple Leafs', ?)", (KO, KO))
    bid = rb.add_bet(db, date=YDAY, sport="nhl",
                     match="Boston Bruins vs Toronto Maple Leafs", market="ml",
                     side="home", point="", stake_pct=0.005, odds=1.9,
                     fair_prob=0.55)
    calls = []

    def fake_hj_update(d, data, now=None):
        calls.append("nhl")
        d.execute("INSERT OR REPLACE INTO nhl_results (game_id, hg, ag, last_period) "
                  "VALUES (9, 4, 2, 'REG')")
        d.commit()
        return 1

    monkeypatch.setattr(picks, "grade", fake_grade)
    monkeypatch.setattr(hj, "update_results", fake_hj_update)
    monkeypatch.setattr(bj, "update_results", lambda d, data, now=None: 0)
    rep = settle_loop.evening_settle(db, date=YDAY, now=NOW)
    assert calls == ["nhl"]
    assert rep["real_settled"] == [{"id": bid, "result": "won", "clv": None}]


def test_evening_settle_no_results_leaves_open(tmp_path, monkeypatch):
    path = str(tmp_path / "sl.db")
    db, ids, _ = _seed(path)
    bid = _real_bet(db)
    db.execute("DELETE FROM nhl_results")          # счёт ещё не известен
    db.commit()
    monkeypatch.setattr(picks, "grade", lambda d, now=None: 0)
    rep = settle_loop.evening_settle(db, date=YDAY, now=NOW)
    assert rep["real_settled"] == []
    assert db.execute("SELECT actual_result FROM real_bets WHERE id=?",
                      (bid,)).fetchone()[0] == "open"
    assert len(rep["needs_manual"]) == 5           # все советы без результата


def test_morning_report_tops_clv_and_render(tmp_path):
    path = str(tmp_path / "sl.db")
    db, ids, fake_grade = _seed(path)
    fake_grade(db)
    bid = _real_bet(db)
    rb.settle_bet(db, bid, "won", now=NOW)         # closing 1.75 из nhl_results
    rep = settle_loop.morning_report(db, date=YDAY, now=NOW)
    s = rep["summary"]
    assert s["n"] == 5 and s["won"] == 2 and s["lost"] == 2 and s["pending"] == 1
    assert s["winrate"] == 0.5
    # топ промахов — по уверенности модели: 75% раньше 52%
    assert [t["ref_id"] for t in rep["top_missed"]] == [ids["lost_hi"], ids["lost_lo"]]
    # топ заходов — по edge: 0.62*2.0-1=0.24 > 0.60*1.9-1=0.14
    assert [t["ref_id"] for t in rep["top_won"]] == [ids["won_edge"], ids["won"]]
    assert rep["top_missed"][0]["implied"] == pytest.approx(1 / 1.4, abs=1e-3)
    # CLV: совет won (1.9/1.8-1) + реальная (1.9/1.75-1)
    assert s["clv_n"] == 2
    assert s["avg_clv"] == pytest.approx((1.9 / 1.8 - 1 + 1.9 / 1.75 - 1) / 2, abs=1e-3)
    assert len(rep["real"]) == 1
    text = settle_loop.render_report(rep)
    assert "Вчерашний отчёт" in text and "Топ-3 промаха" in text and "Топ-3 захода" in text
    assert "Реальные ставки" in text and "winrate 50.0%" in text


def test_cli_evening_settle_and_morning_report(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "sl.db")
    db, ids, fake_grade = _seed(path)
    db.close()
    monkeypatch.setattr(picks, "grade", fake_grade)
    rc = cli.main(["evening-settle", "--date", YDAY, "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and f"settle за {YDAY}" in out and "вручную" in out
    rc = cli.main(["morning-report", "--date", YDAY, "--db", path, "--json"])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and rep["summary"]["won"] == 2
    rc = cli.main(["morning-report", "--date", YDAY, "--db", path])
    assert rc == 0 and "Вчерашний отчёт" in capsys.readouterr().out
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        settle_loop._target_day("16.12.2026", NOW)


def test_daily_alerts_appends_report_without_touching_logic(tmp_path, monkeypatch):
    from footy import daily_alerts as da, value_bets as vb
    path = str(tmp_path / "sl.db")
    db, ids, fake_grade = _seed(path)
    fake_grade(db)
    monkeypatch.setattr(vb, "find", lambda *a, **k: [])
    monkeypatch.setattr(vb, "find_decayed", lambda *a, **k: [])
    monkeypatch.setattr(vb, "find_value_expresses", lambda *a, **k: [])
    monkeypatch.setattr(vb, "_stopped_today", lambda *a, **k: False)
    sent = []
    n = da.send_daily_picks(db, send=lambda c, t: sent.append(t), recipients=[1],
                            now=NOW, with_journal=False)
    assert n == 0 and len(sent) == 1
    assert "Сегодня валуев нет" in sent[0] and "Вчерашний отчёт" in sent[0]
    # отчёт — в конце, после основного текста (правил риска в «нет валуев» нет)
    assert "Правила риск" not in sent[0] or \
        sent[0].index("Вчерашний отчёт") > sent[0].index("Правила риск")
    block = settle_loop.render_report(settle_loop.morning_report(db, date=YDAY,
                                                                 now=NOW))
    assert sent[0].endswith(block)
    sent.clear()
    da.send_daily_picks(db, send=lambda c, t: sent.append(t), recipients=[1],
                        now=NOW, with_journal=False, with_report=False)
    assert "Вчерашний отчёт" not in sent[0]


def test_dashboard_daily_report_block(tmp_path, monkeypatch):
    from footy import dashboard
    path = str(tmp_path / "sl.db")
    db, ids, fake_grade = _seed(path)
    fake_grade(db)
    db.close()
    monkeypatch.setattr(settle_loop, "datetime", _FakeDT)
    d = dashboard.collect(path)
    assert "daily_report" in d and d["daily_report"]["summary"]["n"] == 5
    assert d["daily_report"]["date"] == YDAY
