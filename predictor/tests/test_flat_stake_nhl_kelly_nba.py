"""Флэт-стейк NHL 1% банка против Келли для NBA (20.12)."""
from datetime import timedelta

from footy import vbank
from test_form_corridors_fatigue import NOW, _cand2


def test_flat_stake_nhl_kelly_nba(tmp_path):
    """NHL: фиксированный 1% банка (100₽ при 10 000); NBA — Келли с потолком."""
    db = vbank.connect(str(tmp_path / "fl.db"))
    ko = (NOW + timedelta(hours=2)).isoformat()
    _cand2(db, ko, 0.72, 1.50, "Победа H", ["ml", "home"])   # NHL EV +8%
    assert vbank.decide(db, NOW) == 1
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
               "grp, sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "NBA", "H2", "A2", "ТМ 220.5", "total", "basketball",
                0.70, 0.70, 1.50, "pari", 0.05,
                '{"key": ["totals", "under", "220.5"]}', NOW.isoformat(), "ru"))
    db.commit()
    assert vbank.decide(db, NOW) == 1
    stakes = [r["stake"] for r in db.execute(
        "SELECT stake FROM coupons WHERE source='bank' ORDER BY id")]
    assert stakes == [100.0, 70.0]   # NHL флэт 1%, NBA Келли (потолок 0.7%)
    db.close()
