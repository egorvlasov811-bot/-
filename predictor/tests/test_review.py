from datetime import datetime, timezone

from footy import picks, review

NOW = datetime(2026, 10, 26, 6, 0, tzinfo=timezone.utc)


def _db(tmp_path):
    return picks.connect(str(tmp_path / "r.db"))


def _settle(db, pid, res):
    db.execute("UPDATE picks SET result=? WHERE id=?", (res, pid))
    db.commit()


def test_tune_blocks_bleeding_segment_and_unblocks(tmp_path):
    db = _db(tmp_path)
    for i in range(30):     # Ж/К 55–65%: обещали 60%, зашло 30% по 1.7 → ROI −49%
        pid = picks.add_pick(db, source="footy", home=f"H{i}", away="A", kickoff="2026-10-20",
                             bet="Ж/К ТБ (3.5)", prob=0.60, price=1.7, status="VALUE")
        _settle(db, pid, 1.0 if i < 9 else 0.0)
    seg = review.segments(review._settled(db, "2026-10-01", ("footy",)))
    ch = review.tune(db, seg, "2026-10-26")
    assert ch and "Ж/К 55–65%" in ch[0] and review.is_blocked(db, "cards", 0.6)
    assert review.tune(db, seg, "2026-10-26") == []            # уже в списке
    seg["cards|55–65%"].update(roi=0.05, act=0.62)
    assert "снова советую" in review.tune(db, seg, "2026-11-10")[0]
    assert not review.is_blocked(db, "cards", 0.6)


def test_explain_kinds():
    r = {"bet": "ТБ (1.5)", "grp": "goals", "home": "A", "away": "B", "prob": 0.84, "price": 1.18}
    t = review.explain(r, {"hg": 0, "ag": 0})
    assert "счёт 0:0" in t and "дисперсия" in t
    r2 = {"bet": "Ж/К ТБ (3.5)", "grp": "cards", "home": "A", "away": "B", "prob": 0.5, "price": 1.8}
    t2 = review.explain(r2, {"hg": 1, "ag": 1, "yc": 2, "cards_mean": 4.1})
    assert "жёлтых 2 (Pinnacle ждал 4.1)" in t2 and "ниже честной" in t2


def test_safe_fraction_shrinks_with_volatility():
    steady = [1.2] * 8 + [0.0] * 2          # +−: 80% по 1.2
    wild = [3.0] * 3 + [0.0] * 7            # 30% по 3.0
    f1, _ = review.safe_fraction(steady * 3)
    f2, _ = review.safe_fraction(wild * 3)
    assert 0 < f2 <= f1


def test_run_text_and_auto_limit(tmp_path):
    db = _db(tmp_path)
    pid = picks.add_pick(db, source="footy", home="Arsenal", away="Chelsea", kickoff="2026-10-25T15:00:00Z",
                         bet="ТБ (1.5)", prob=0.84, price=1.18, status="PLAY")
    _settle(db, pid, 0.0)
    review.set_bankroll(db, 5000, auto=True)
    t = review.run(db, NOW)
    assert "Почему не зашло" in t and ("Arsenal" in t or "Арсенал" in t)
    assert "банк 5000₽" in t and picks.get_limit(db) is not None


def test_pushes_left_out_of_calibration():
    from footy import review
    rows = [{"prob": 0.7, "result": 1.0, "price": 1.5, "status": "PLAY", "grp": "handicap"},
            {"prob": 0.7, "result": 0.5, "price": 1.5, "status": "PLAY", "grp": "handicap"}]
    name, n, exp, act = review.calibration(rows)[0]
    assert n == 1 and act == 1.0
    seg = review.segments(rows)["handicap|65–75%"]
    assert seg["n"] == 2 and seg["act"] == 1.0
