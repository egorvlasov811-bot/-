"""OT rate (19.12, shadow): доля OT/SO за сезон из nhl_results в nhl_team_form,
payload ot_rate_home/away, строка в боте/дашборде; EV/prob не меняются."""
from datetime import datetime, timedelta, timezone

from footy import hockey_journal as hj, preliminary_picks as pp, team_form

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _results_db(tmp_path):
    db = hj.connect(str(tmp_path / "ot.db"))
    start = (NOW - timedelta(days=2)).isoformat()
    snaps = [(1, 1, "H", "A"), (2, 1, "H", "A"),   # дубль снимка g1 — дедуп
             (3, 2, "A", "H"), (4, 3, "H", "B"), (5, 4, "B", "H")]
    for i, gid, home, away in snaps:
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)", (i, NOW.isoformat(), gid, home, away, start))
    for gid, lp in ((1, "OT"), (2, "REG"), (3, "SO"), (4, "OT")):
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (gid, 2, 1, lp))
    db.commit()
    return db


def test_ot_rates_from_results(tmp_path):
    db = _results_db(tmp_path)
    rates = team_form.ot_rates(db)
    assert abs(rates["H"] - 0.75) < 1e-9   # OT, REG, SO, OT из 4
    assert abs(rates["A"] - 0.5) < 1e-9    # OT, REG из 2 (дубль снимка не считается)
    assert abs(rates["B"] - 1.0) < 1e-9    # SO, OT из 2
    db.close()


def test_fill_writes_ot_rate(tmp_path):
    db = _results_db(tmp_path)

    class N:
        def range(self, a, b):
            return []

    entries = [{"home": "H", "away": "A", "start": (NOW + timedelta(hours=5)).isoformat(),
                "g_home": None, "g_away": None}]
    assert team_form.fill(db, entries, now=NOW, nhl=N(), moneypuck=False) == 2
    assert abs(team_form.latest(db, "H", NOW)["ot_rate"] - 0.75) < 1e-9
    assert abs(team_form.latest(db, "A", NOW)["ot_rate"] - 0.5) < 1e-9
    db.close()


def test_payload_and_ev_unchanged(tmp_path):
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    db.executescript(team_form.SCHEMA)
    base = {p["label"]: p for p in pp.collect_picks(db, now=PNOW)}
    for team in ("Колорадо", "Айлендерс"):
        db.execute("INSERT INTO nhl_team_form (team, taken_at, ot_rate, goalie_status) "
                   "VALUES (?,?,0.25,'confirmed')", (team, PNOW.isoformat()))
    db.commit()
    legs = pp.collect_picks(db, now=PNOW)
    col = next(p for p in legs if p["home"] == "Колорадо" and p["market"] == "ml")
    assert col["ot_rate_home"] == 0.25 and col["ot_rate_away"] == 0.25
    assert col["features"]["ot_rate"] == {"home": 0.25, "away": 0.25}
    for p in legs:                      # shadow: EV/prob/отбор не тронуты
        b = base[p["label"]]
        assert (p["ev"], p["prob"], p["prob_adj"], p["is_value"]) == \
               (b["ev"], b["prob"], b["prob_adj"], b["is_value"])
    text = pp.render(legs)
    assert "⏱️ OT rate: home 25%, away 25%" in text
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "⏱️ OT rate: home" in html and "p.ot_rate_home" in html


def test_high_ot_rate_badge(tmp_path):
    """бейдж «⚠️ высокая доля OT» строго при > 0.25 (0.25 — без бейджа);
    только отображение, EV не тронут."""
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    db.executescript(team_form.SCHEMA)
    db.execute("INSERT INTO nhl_team_form (team, taken_at, ot_rate) "
               "VALUES ('Колорадо', ?, 0.3)", (PNOW.isoformat(),))
    db.execute("INSERT INTO nhl_team_form (team, taken_at, ot_rate) "
               "VALUES ('Айлендерс', ?, 0.25)", (PNOW.isoformat(),))
    db.commit()
    legs = pp.collect_picks(db, now=PNOW)
    col = next(p for p in legs if p["home"] == "Колорадо" and p["market"] == "ml")
    assert col["ev"] == col["prob_adj"] * col["price"] - 1   # shadow, не гейт
    assert "⏱️ OT rate: home 30%, away 25% ⚠️ высокая доля OT" in pp.render(legs)
    db.execute("UPDATE nhl_team_form SET ot_rate=0.25 WHERE team='Колорадо'")
    db.commit()
    assert "⚠️ высокая доля OT" not in pp.render(pp.collect_picks(db, now=PNOW))
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "высокая доля OT" in html and "0.25" in html
    db.close()
