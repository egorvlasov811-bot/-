from datetime import datetime, timezone

from footy import vbank, watch


class RB:
    def __init__(self, price):
        self.price = price

    def prices(self, home, away, kickoff, comp=""):
        return {"pari": {"1x2": {"home": self.price, "draw": 3.5, "away": 5.0}}}

    def us_prices(self, *a):
        return {}


NOW = datetime(2026, 10, 23, 12, tzinfo=timezone.utc)


def _db(tmp_path):
    db = vbank.connect(str(tmp_path / "w.db"))
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, prob, "
               "padj, price, book, ev, ref, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               ("2026-10-23", "2026-10-23T19:00:00Z", "PD", "Deportivo Alavés", "Málaga CF", "П1",
                "outcome", 0.58, 0.58, 1.70, "marathon", -0.014,
                '{"k": "fb", "g": "1x2", "l": "П1 Алавес", "s": "home"}', "2026-10-23T09:48:00"))
    db.commit()
    return db


def test_alert_once_when_price_reaches_need(tmp_path):
    db = _db(tmp_path)
    assert watch.scan(db, RB(1.70), NOW) == []                 # ниже 1.75 — молчим
    hits = watch.scan(db, RB(1.76), NOW)
    assert len(hits) == 1 and hits[0]["need"] == 1.75
    assert "Пари <b>1.76</b>" in watch.render(hits)
    assert watch.scan(db, RB(1.77), NOW) == []                 # уже сообщили
    assert len(watch.scan(db, RB(1.82), NOW)) == 1             # выросло ещё на 0.05+
    assert db.execute("SELECT price FROM vbank_cands").fetchone()[0] == 1.82


def test_no_alert_after_kickoff(tmp_path):
    db = _db(tmp_path)
    late = datetime(2026, 10, 23, 18, 50, tzinfo=timezone.utc)
    assert watch.scan(db, RB(2.0), late) == []


def test_drift_raises_bar_when_pari_moved_against(tmp_path):
    db = _db(tmp_path)
    ref = {"k": "fb", "g": "1x2", "l": "П1 Алавес", "s": "home"}
    q0 = watch.implied({"1x2": {"home": 1.70, "draw": 3.5, "away": 5.0}}, ref)
    db.execute("UPDATE vbank_cands SET q0=?, qbook='pari'", (q0,))
    db.commit()
    # Пари подняла П1 до 1.76, потому что рынок ушёл против хозяев: с поправкой порог выше
    assert watch.scan(db, RB(1.76), NOW) == []
    hits = watch.scan(db, RB(1.95), NOW)
    assert hits and hits[0]["drift"] < 0 and hits[0]["need"] > 1.75
