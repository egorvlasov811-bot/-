from footy import own_elo


def _ms():
    ms = []
    for i in range(60):          # A сильнее B, C — середняк
        d = f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}"
        ms.append({"date": d, "home": "A", "away": "B", "hg": 2, "ag": 0, "close": None})
        ms.append({"date": d, "home": "C", "away": "A", "hg": 0, "ag": 1, "close": None})
        ms.append({"date": d, "home": "B", "away": "C", "hg": 1, "ag": 1, "close": None})
    return ms


def test_elo_orders_teams_and_gives_probs():
    e = own_elo.Elo()
    for m in _ms():
        e.update(m)
    assert e.r["A"] > e.r["C"] > e.r["B"]
    p = own_elo.probs(e, "A", "B", 2.6)
    assert p["home"] > 0.6 and abs(sum(p.values()) - 1) < 1e-6
    # хозяева получают преимущество
    assert own_elo.probs(e, "C", "C", 2.6)["home"] > own_elo.probs(e, "C", "C", 2.6)["away"]


def test_newcomer_starts_below_mean():
    e = own_elo.Elo()
    for m in _ms():
        e.update(m)
    assert e.rating("New FC") < e.mean() + 1e-9


def test_season_gap_regresses_to_mean():
    e = own_elo.Elo()
    for m in _ms():
        e.update(m)
    spread = e.r["A"] - e.r["B"]
    e.update({"date": "2026-12-31", "home": "C", "away": "C2", "hg": 0, "ag": 0, "close": None})
    assert e.r["A"] - e.r["B"] < spread
