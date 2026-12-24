"""Спека 24.12: NBA strategy берёт только market='totals' AND side='under'
(ml/spreads/over — отрицательный CLV). NHL/premium/shadow не трогаются;
меняется только used=1 для NBA strategy."""
import json
from datetime import datetime, timedelta, timezone

from footy import vbank

NOW = datetime.now(timezone.utc)
DAY = NOW.date().isoformat()
KO = (NOW + timedelta(hours=2)).isoformat()


def _cand(db, sport, market, side, point="", padj=0.70, price=1.60, home="H", away="A"):
    ref = json.dumps({"k": "us", "sp": sport, "conf": True,
                      "key": [market, side, point]})
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, sport, "
               "prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (DAY, KO, home, away, f"{market} {side}", "total", sport,
                padj, padj, price, "pari", padj * price - 1, ref, KO, "ru"))
    db.commit()


def test_nba_totals_under_passes_and_nhl_unchanged(tmp_path):
    db = vbank.connect(str(tmp_path / "n1.db"))
    _cand(db, "basketball", "totals", "under", "220.5")
    _cand(db, "hockey", "ml", "home", home="N1", away="N2", padj=0.684, price=1.55)
    assert vbank.decide(db, now=NOW) == 2   # NBA totals/under + NHL ml обе ставятся
    used = db.execute("SELECT sport, used FROM vbank_cands ORDER BY sport").fetchall()
    assert all(r["used"] == 1 for r in used)


def test_nba_totals_over_not_staked(tmp_path):
    db = vbank.connect(str(tmp_path / "n2.db"))
    _cand(db, "basketball", "totals", "over", "220.5")
    assert vbank.decide(db, now=NOW) == 0
    assert db.execute("SELECT used FROM vbank_cands").fetchone()[0] == 0


def test_nba_ml_not_staked(tmp_path):
    db = vbank.connect(str(tmp_path / "n3.db"))
    _cand(db, "basketball", "ml", "home")
    assert vbank.decide(db, now=NOW) == 0
    assert db.execute("SELECT used FROM vbank_cands").fetchone()[0] == 0
