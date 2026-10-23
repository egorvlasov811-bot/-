from datetime import datetime, timezone

from footy import picks, vbank


def _cand(db, home, bet, prob, price, day="2026-10-24", grp="goals"):
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, prob, "
               "padj, price, book, ev) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (day, day + "T18:00:00Z", "PL", home, home + " B", bet, grp, prob, prob, price,
                "pari", prob * price - 1))
    db.commit()


NOW = datetime(2026, 10, 23, 12, tzinfo=timezone.utc)


def test_single_and_express_choice(tmp_path):
    db = vbank.connect(str(tmp_path / "b.db"))
    _cand(db, "A", "ТБ (2.5)", 0.60, 1.80)     # +8% — одинар
    _cand(db, "C", "П1", 0.58, 1.78)           # +3.2% — одинар
    _cand(db, "D", "ТБ (1.5)", 0.75, 1.37)     # +2.75% — в экспресс
    _cand(db, "E", "1X", 0.80, 1.28)           # +2.4% — в экспресс
    _cand(db, "F", "ТБ (1.5)", 0.82, 1.25)     # +2.5% — в экспресс (3 ноги ≈ +7.8%)
    assert vbank.decide(db, NOW) == 3
    cs = db.execute("SELECT note, stake, price FROM coupons WHERE source='bank'").fetchall()
    kinds = sorted(c["note"] for c in cs)
    assert kinds == ["express", "single", "single"]
    st = vbank.state(db)
    assert all(c["stake"] <= vbank.MAX_SHARE * vbank.START for c in cs)
    assert st["locked"] == sum(c["stake"] for c in cs)
    assert vbank.decide(db, NOW) == 0                  # один матч — одна ставка


def test_bank_settles_through_archive(tmp_path):
    db = vbank.connect(str(tmp_path / "b.db"))
    _cand(db, "A", "ТБ (2.5)", 0.60, 1.80)
    vbank.decide(db, NOW)
    db.execute("UPDATE picks SET result=1 WHERE source='bank'")
    picks._grade_coupons(db)
    st = vbank.state(db)
    c = st["settled"][0]
    assert st["bank"] == vbank.START + c["stake"] * 0.8
    assert "Виртуальный банк" in vbank.render(db, NOW)


def test_learning_shrinks_overconfident_segment(tmp_path):
    db = vbank.connect(str(tmp_path / "b.db"))
    for i in range(30):   # карточки «60%» заходят 1 из 3
        picks.add_pick(db, source="paper", home=f"H{i}", away="X", kickoff="2026-10-20",
                       bet="Ж/К ТМ (3.5)", prob=0.6, status="TOP")
    db.execute("UPDATE picks SET result = CASE WHEN id % 3 = 0 THEN 1 ELSE 0 END")
    seg = vbank.learn(db)
    k = seg[("football", "cards", "55-70")]["k"]
    assert k < 0.8
    assert vbank.adjust(0.6, "cards", seg) < 0.5
    assert vbank.adjust(0.6, "goals", seg) == 0.6      # нет данных — без поправки


def test_report_days():
    assert vbank.due(datetime(2026, 10, 26)) and vbank.due(datetime(2026, 10, 29))
    assert not vbank.due(datetime(2026, 10, 27))


def test_reanalysis_refreshes_price(tmp_path, monkeypatch):
    db = vbank.connect(str(tmp_path / "b.db"))
    sql = ("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, prob, padj, "
           "price, book, ev) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(day, home, away, bet) "
           "DO UPDATE SET price=excluded.price, ev=excluded.ev WHERE used=0")
    row = ["2026-10-24", "2026-10-24T18:00:00Z", "PL", "A", "B", "П1", "outcome", 0.6, 0.6]
    db.execute(sql, row + [1.65, "pari", -0.01])
    db.execute(sql, row + [1.80, "pari", 0.08])
    assert db.execute("SELECT price FROM vbank_cands").fetchone()[0] == 1.80


def test_us_uses_average_price(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("FOOTY_BANK", "1")
    db = vbank.connect(str(tmp_path / "b.db"))
    g = SimpleNamespace(home="Colorado Avalanche", away="Tampa Bay Lightning",
                        start="2099-10-24T01:00:00Z")
    good = SimpleNamespace(label="ТБ 6.5", prob=0.55, best=2.15, avg=1.95)    # avg: +7%
    thin = SimpleNamespace(label="ТМ 6.5", prob=0.50, best=2.10, avg=1.85)    # avg: −7.5%
    assert vbank.record_us("hockey", SimpleNamespace(game=g, bets=[good, thin]), db) == 1
    r = db.execute("SELECT sport, bet, price FROM picks WHERE source='bank'").fetchone()
    assert (r["sport"], r["bet"], r["price"]) == ("hockey", "ТБ 6.5", 1.95)
