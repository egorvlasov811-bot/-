from datetime import datetime, timezone

from footy import match_recap as mr, picks


def _db():
    return picks.connect(":memory:")


def test_recap_sent_once_after_settle():
    db = _db()
    ko = "2026-10-28T19:45:00Z"
    mr.remember(db, 7, "football", "AS Roma", "Cagliari Calcio", ko,
                [("TOP", "1X", 0.90, 1.06, "pari"), ("PRICE", "П1", 0.72, 1.33, "pari")])
    mr.remember(db, 7, "football", "AS Roma", "Cagliari Calcio", ko,     # повторный показ
                [("TOP", "1X", 0.91, 1.05, "pari")])
    picks.add_pick(db, source="footy", home="AS Roma", away="Cagliari Calcio", kickoff=ko,
                   bet="ТМ (3.5)", prob=0.64, price=1.52, status="PLAY")
    db.commit()
    assert db.execute("SELECT count(*) FROM picks WHERE source='card'").fetchone()[0] == 2
    out = []
    send = lambda chat, text: out.append((chat, text))
    early = datetime(2026, 10, 28, 21, 0, tzinfo=timezone.utc)
    assert mr.run(db, send, early) == 0                     # матч ещё идёт
    late = datetime(2026, 10, 29, 6, 0, tzinfo=timezone.utc)
    assert mr.run(db, send, late) == 0                      # не рассчитан — ждём
    db.execute("UPDATE picks SET result=1 WHERE bet IN ('1X','П1')")
    db.execute("UPDATE picks SET result=0 WHERE bet='ТМ (3.5)'")
    db.execute("INSERT INTO match_stats (sport, home, away, day, hg, ag, yc, corners) "
               "VALUES ('football','AS Roma','Cagliari Calcio','2026-10-28',3,1,4,9)")
    assert mr.run(db, send, late) == 1
    chat, text = out[0]
    assert chat == 7 and "3:1" in text
    assert "Самый вероятный: ✅ 1X · 90% @ 1.06" in text
    assert "Ближе всего к цене: ✅ П1 · 72% @ 1.33" in text
    assert "Советы: 0 из 1" in text and "❌ ТМ (3.5) · 64% @ 1.52 [PLAY]" in text
    assert mr.run(db, send, late) == 0                      # второй раз не шлём


def test_hockey_items():
    class B:
        def __init__(self, label, prob, best, ru=None):
            self.label, self.prob, self.best, self.ru, self.ru_book = label, prob, best, ru, "pari"

    class V:
        likely = B("ТБ 4 (осн. время)", 0.85, 1.17, 1.13)
        bets = [likely, B("Победа Edmonton Oilers (с ОТ)", 0.66, 1.55, 1.50),
                B("ТМ 6.5 (осн. время)", 0.60, 1.68, 1.60)]
    it = mr.hockey_items(V())
    assert it[0][:2] == ("TOP", "ТБ 4 (осн. время)")
    assert it[1][:2] == ("PRICE", "Победа Edmonton Oilers (с ОТ)")


def test_group_of_handicap_plus_is_not_combo():
    assert picks.group_of("Фора Los Angeles Kings +2 (осн. время)") == "handicap"
    assert picks.group_of("П1 + ТБ 1.5") == "combo"
    assert picks.group_of("1X и ТБ 1.5") == "combo"
