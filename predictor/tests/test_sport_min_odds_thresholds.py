"""Sport-specific пол кэфа «Песка» (20.12): NHL 1.4, basketball/football 1.3."""
from datetime import timedelta

from footy import vbank
from test_form_corridors_fatigue import NOW, _cand2, _reset


def test_sport_min_odds_thresholds(tmp_path):
    """NHL: кэф 1.3 не проходит (пол 1.4), 1.45 — проходит; NBA — пол 1.3."""
    db = vbank.connect(str(tmp_path / "od.db"))
    ko = (NOW + timedelta(hours=2)).isoformat()
    _cand2(db, ko, 0.8308, 1.30, "Победа H", ["ml", "home"])   # EV +8%, кэф мал
    assert vbank.decide(db, NOW) == 0
    db.execute("UPDATE vbank_cands SET price=1.45, padj=0.75, prob=0.75, "
               "ev=0.75*1.45-1")
    db.commit()                                               # EV +8.75%, кэф 1.45
    assert vbank.decide(db, NOW) == 1
    _reset(db)
    db.execute("DELETE FROM vbank_cands")
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
               "grp, sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "NBA", "H3", "A3", "ТМ 220.5", "total", "basketball",
                1.05 / 1.35, 1.05 / 1.35, 1.35, "pari", 0.05,
                '{"key": ["totals", "under", "220.5"]}', NOW.isoformat(), "ru"))
    db.commit()
    assert vbank.decide(db, NOW) == 1     # NBA кэф 1.35 ≥ 1.3, EV +5% ≥ 5%
    db.close()
