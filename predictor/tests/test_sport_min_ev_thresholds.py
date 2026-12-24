"""Sport-specific порог EV «Песка» (20.12): NHL 8%, basketball/football 5%."""
from datetime import timedelta

from footy import vbank
from test_form_corridors_fatigue import NOW, _cand2, _reset


def test_sport_min_ev_thresholds(tmp_path):
    """NHL: EV 5% не проходит, 9% проходит; basketball/football — порог 5%."""
    db = vbank.connect(str(tmp_path / "ev.db"))
    ko = (NOW + timedelta(hours=2)).isoformat()
    _cand2(db, ko, 0.70, 1.50, "Победа H", ["ml", "home"])   # NHL EV +5%
    assert vbank.decide(db, NOW) == 0
    db.execute("UPDATE vbank_cands SET padj=0.7267, prob=0.7267, ev=0.7267*1.5-1")
    db.commit()                                              # NHL EV +9%
    assert vbank.decide(db, NOW) == 1
    _reset(db)
    db.execute("DELETE FROM vbank_cands")
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
               "grp, sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "NBA", "H2", "A2", "ТМ 220.5", "total", "basketball",
                0.70, 0.70, 1.50, "pari", 0.05,
                '{"key": ["totals", "under", "220.5"]}', NOW.isoformat(), "ru"))
    db.commit()
    assert vbank.decide(db, NOW) == 1                        # NBA EV +5% проходит
    _reset(db)
    db.execute("UPDATE vbank_cands SET padj=0.69, prob=0.69, ev=0.69*1.5-1")
    db.commit()                                              # EV +3.5% < 5%
    assert vbank.decide(db, NOW) == 0
    db.close()
