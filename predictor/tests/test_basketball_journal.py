from datetime import datetime, timezone
from types import SimpleNamespace

from footy import basketball_journal as bj
from footy.data.nba import NbaGame, NbaLine


def _bet(key, label, prob, best=None, ru=None, pick=None, model=None):
    return SimpleNamespace(key=key, label=label, prob=prob, best=best, ru=ru,
                           model=model, pick_price=pick)


def _view():
    g = NbaGame(1, "2026-01-15", "2026-01-15T19:00:00Z", "Home", "Away", "H", "A", "pre")
    v = SimpleNamespace(
        game=g, model={"p_home": 0.6, "margin": 3.0, "total": 231.0},
        line={"ml": {"home": 0.55, "away": 0.45}},
        bets=[_bet(("ml", "home"), "Победа Home", 0.55, best=1.90, ru=1.95,
                   pick=1.95, model=0.60),
              _bet(("totals", "over", "220.5"), "ТБ 220.5", 0.56, best=1.90,
                   ru=1.92, pick=1.92, model=0.55)],
        picks=[])
    v.picks = [(v.bets[0], "средняя")]
    return v


class _Data:
    def day(self, d):
        if d.isoformat() != "2026-01-15":
            return []
        return [NbaGame(1, "2026-01-15", "2026-01-15T19:00:00Z", "Home", "Away",
                        "H", "A", "post", 118, 110)]

    def line(self, g):
        return NbaLine(ml_home=1.65, ml_away=2.35, spread=-4.5, total=228.5)


def test_journal_records_grades_and_reports(tmp_path):
    db = bj.connect(str(tmp_path / "t.db"))
    sid = bj.record(db, _view(), now=datetime(2026, 1, 15, 12, tzinfo=timezone.utc))
    assert sid
    assert bj.update_results(db, _Data()) == 1
    rep = bj.report(db)
    assert rep["matches"] == 1 and rep["picks"] == 1
    assert abs(rep["roi"] - 0.95) < 1e-9          # победа Home зашла по кэфу 1.95
    assert rep["clv_n"] == 1 and rep["clv_mean"] > 0.1   # 1.95 против честного закрытия ~1.70
    m = rep["markets"]["totals"]
    assert m["n"] == 1 and m["hit"] == 1.0 and m["bets"] == 1 and m["roi"] > 0
    txt = bj.render_report(rep)
    assert "ЖУРНАЛ NBA" in txt and "CLV по победе" in txt


def test_outcome_pushes_and_sides():
    assert bj.outcome("ml", "away", "", 100, 105) == 1
    assert bj.outcome("ml", "home", "", 100, 105) == -1
    assert bj.outcome("totals", "over", "220", 115, 105) == 0    # ровно 220 — возврат
    assert bj.outcome("totals", "under", "220.5", 115, 105) == 1   # 220 < 220.5 — зашло
    assert bj.outcome("spreads", "home", "-5", 105, 100) == 0    # 5+(-5)=0 — возврат
    assert bj.outcome("spreads", "home", "-5", 106, 100) == 1
    assert bj.outcome("spreads", "away", "5.5", 106, 100) == -1  # −6+5.5 < 0 — не покрыла
    assert bj.outcome("team", "home_over", "115", 120, 100) == 1
    assert bj.outcome("team", "away_over", "110.5", 120, 100) == -1
    assert bj.outcome("team", "home_under", "120", 120, 100) == 0   # ровно 120 — возврат
