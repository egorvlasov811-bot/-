"""Обучение песочницы на доп. рынках (extra_lines) и периодный расчёт ставок:
settle_us с голами по периодам, grade через nhl_results, кандидаты vbank."""
import json
import types
from datetime import datetime, timedelta, timezone

from footy import hockey_journal as hj, picks, vbank

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
TP = (2, 0, 1, 1, 0, 2)      # hp1=2 ap1=0 hp2=1 ap2=1 hp3=0 ap3=2
PER = (2, 2, 2)


def test_settle_us_period_marks():
    f = picks.settle_us
    assert f("ТБ 1.5 (1-й период)", "H", "A", 3, 1, periods=PER) == 1.0
    assert f("ТМ 1.5 (1-й период)", "H", "A", 3, 1, periods=PER) == 0.0
    assert f("ИТБ H 1.5 (1-й период)", "H", "A", 3, 1, team_periods=TP) == 1.0
    assert f("ИТБ A 0.5 (1-й период)", "H", "A", 3, 1, team_periods=TP) == 0.0
    assert f("Фора H -1.5 (1-й период)", "H", "A", 3, 1, team_periods=TP) == 1.0
    assert f("Победа H (1-й период)", "H", "A", 3, 1, team_periods=TP) == 1.0
    assert f("ТБ 1.5 (2-й период)", "H", "A", 3, 1, team_periods=TP) == 1.0
    # без периодных данных — не рассчитать (и НЕ по итоговому счёту)
    assert f("ТБ 1.5 (1-й период)", "H", "A", 3, 1) is None
    assert f("ИТБ H 1.5 (1-й период)", "H", "A", 3, 1, periods=PER) is None
    # половины/четверти NBA не хранятся
    assert f("ТБ 109.5 (1-я половина)", "H", "A", 110, 100) is None
    # обычные метки не затронуты
    assert f("ТБ 5.5", "H", "A", 4, 2) == 1.0
    assert f("ИТБ H 2.5", "H", "A", 3, 1) == 1.0


def test_nhl_periods_lookup_and_grade(tmp_path, monkeypatch):
    path = str(tmp_path / "g.db")
    picks.connect(path).close()
    db = hj.connect(path)
    start = (NOW - timedelta(hours=6)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 77, 'Boston Bruins', 'Toronto Maple Leafs', ?)",
               (NOW.isoformat(), start))
    db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, p1, p2, p3, "
               "hp1, ap1, hp2, ap2, hp3, ap3) VALUES (77, 3, 1, 'REG', 2, 2, 2, 2, 0, 1, 1, 0, 2)")
    ko = start
    per, tp = picks._nhl_periods(db, "Boston Bruins", "Toronto Maple Leafs", ko)
    assert per == (2, 2, 2) and tp == TP
    pid = picks.add_pick(db, source="bank", sport="hockey", home="Boston Bruins",
                         away="Toronto Maple Leafs", kickoff=ko,
                         bet="ИТБ Boston Bruins 1.5 (1-й период)", prob=0.65, price=1.8)
    assert pid
    monkeypatch.setattr(picks, "_find_us",
                        lambda res, sport, home, away, ko: {"hg": 3, "ag": 1, "final": True})
    n = picks.grade(db, res=object(), now=NOW)
    assert n >= 1
    r = db.execute("SELECT result FROM picks WHERE id=?", (pid,)).fetchone()
    assert r["result"] == 1.0


def _view():
    return types.SimpleNamespace(
        game=types.SimpleNamespace(home="H", away="A",
                                   start=(NOW + timedelta(hours=5)).isoformat()),
        bets=[], ru_odds={}, goalies=None, sgp_matrix=None)


def _seed_extra(db, sport="hockey"):
    from footy import extra_markets as em
    db.executescript(em.SCHEMA)
    rows = [("team_totals_p1", "team1_over", "1.5", 0.65, 1.8, "pari"),
            ("totals_p1", "over", "1.5", 0.62, 1.75, "fonbet"),
            ("totals_h1", "over", "109.5", 0.6, 1.8, "pari"),
            ("team_totals", "team1_over", "2.5", 0.66, 1.85, "pari")]
    for market, side, point, fair, ru, book in rows:
        db.execute("INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, "
                   "market, side, point, fair, ru, ev, home, away, start, best_book) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sport, "evX", NOW.isoformat(), market, side, point, fair, ru,
                    fair * ru - 1, "H", "A",
                    (NOW + timedelta(hours=5)).isoformat(), book))
    db.commit()


def test_vbank_learns_extra_markets_from_table(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_BANK", "1")
    db = vbank.connect(str(tmp_path / "v.db"))
    _seed_extra(db)
    vbank.record_us("hockey", _view(), db=db)
    rows = db.execute("SELECT bet, ref FROM vbank_cands").fetchall()
    extra = [r for r in rows if json.loads(r["ref"]).get("k") == "extra"]
    labels = {r["bet"] for r in extra}
    assert "ИТБ H 1.5 (1-й период)" in labels
    assert "ТБ 1.5 (1-й период)" in labels
    assert "ИТБ H 2.5" in labels
    # мгновенный подхват: новая запись в extra_lines — сразу кандидат,
    # без ожидания «накопления»
    db.execute("INSERT OR REPLACE INTO extra_lines (sport, game_id, taken_at, market, "
               "side, point, fair, ru, ev, home, away, start, best_book) VALUES "
               "('hockey', 'evX', ?, 'spreads_p1', 'home', '-0.5', 0.6, 1.8, 0.08, "
               "'H', 'A', ?, 'pari')",
               (NOW.isoformat(), (NOW + timedelta(hours=5)).isoformat()))
    db.commit()
    vbank.record_us("hockey", _view(), db=db)
    labels2 = {r["bet"] for r in db.execute("SELECT bet FROM vbank_cands")}
    assert "Фора H -0.5 (1-й период)" in labels2
    # NBA: только инд. тоталы, периоды не обучаются (нечем рассчитать)
    db2 = vbank.connect(str(tmp_path / "v2.db"))
    _seed_extra(db2, sport="basketball")
    vbank.record_us("basketball", _view(), db=db2)
    labels3 = {r["bet"] for r in db2.execute("SELECT bet FROM vbank_cands")}
    assert "ИТБ H 2.5" in labels3
    assert "ТБ 109.5 (1-я половина)" not in labels3
    assert "ИТБ H 1.5 (1-й период)" not in labels3
