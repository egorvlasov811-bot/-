from types import SimpleNamespace

from footy import paper, picks
from tests.test_props import _d


def test_paper_records_once_per_match_and_grades(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_PAPER", "1")
    db = paper.connect(str(tmp_path / "p.db"))
    d = _d()
    n = paper.record_football(d, db)
    assert n >= 1
    assert paper.record_football(d, db) == 0          # повторный разбор — не дублируем
    rows = db.execute("SELECT status, bet, prob FROM picks WHERE source='paper'").fetchall()
    assert {r["status"] for r in rows} <= {"TOP", "PRICE", "COMBO"}
    assert all(r["prob"] >= 0.55 for r in rows)
    # ставки бумажного журнала рассчитываются тем же settle_football
    for r in rows:
        assert picks.settle_football(r["bet"], d["home"], d["away"], {"hg": 1, "ag": 2}) is not None
    assert "Бумажные ставки" in paper.render(db)


def test_paper_us_and_switch(tmp_path, monkeypatch):
    db = paper.connect(str(tmp_path / "p.db"))
    b = SimpleNamespace(label="ТБ 5.5", prob=0.6, best=1.75)
    b2 = SimpleNamespace(label="Победа Boston Bruins (с ОТ)", prob=0.7, best=1.40)
    v = SimpleNamespace(game=SimpleNamespace(home="Boston Bruins", away="Nashville Predators",
                                             start="2026-10-22T23:00:00Z"), bets=[b, b2])
    assert paper.record_us("hockey", v, db) == 0       # в тестах выключено (conftest)
    monkeypatch.setenv("FOOTY_PAPER", "1")
    assert paper.record_us("hockey", v, db) == 2       # TOP — Бостон, PRICE — ТБ (дороже)
