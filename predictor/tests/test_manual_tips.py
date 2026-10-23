from datetime import date

from footy import manual_tips as mt, picks


def test_parse_and_record_and_match(tmp_path):
    db = picks.connect(str(tmp_path / "t.db"))
    prof, n, errs = mt.record(db, "11124\n24.10\nCruzeiro - Remo: П1 1.75\nПалмейрас - Сантос: ТБ 2.5 1.9\nерунда",
                              today=date(2026, 10, 23))
    assert prof == "11124" and n == 2 and len(errs) == 1
    r = db.execute("SELECT kickoff, price, note FROM picks WHERE bet='П1'").fetchone()
    assert tuple(r) == ("2026-10-24", 1.75, "11124")
    hits = mt.for_match(db, "Cruzeiro", "Remo", "2026-10-24T00:00:00Z")
    assert hits == [{"profile": "11124", "bet": "П1", "price": 1.75}]
    db.execute("UPDATE picks SET result=1 WHERE bet='П1'")
    db.commit()
    assert "11124: 1 из 1" in mt.report(db)
