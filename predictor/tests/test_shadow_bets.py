"""Shadow-ставки (19.12): советы «можно»/0<EV<BOT_MIN_EV пишутся в real_bets
origin='shadow' stake=0; закрываются settle с CLV; утренний блок без P&L;
банковые агрегаты и STOP shadow не видят."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from footy import real_bets as rb, settle_loop

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
DAY = (NOW - timedelta(days=1)).date().isoformat()


def _view(bets):
    return SimpleNamespace(game=SimpleNamespace(home="H", away="A",
                                                start=DAY + "T20:00:00Z"),
                           bets=bets, ru_odds={}, foreign_picks=[])


def _bet(label, prob, ru, key, play_ok=False):
    b = SimpleNamespace(label=label, prob=prob, ru=ru, ru_book="pari", key=key,
                        model=prob, best=None)
    if play_ok:
        b.play_ok = True
    return b


def test_shadow_recorded_stake_zero(tmp_path, monkeypatch):
    db = rb.connect(str(tmp_path / "s.db"))
    monkeypatch.setattr("footy.us_ru.sharp", lambda v, b: True)
    lean = _bet("ТМ 4.5", 0.40, 1.80, ("totals", "under", "4.5"))  # EV −28% «не брать»
    lean.lean_ok = True
    v = _view([
        _bet("Фора A +1.5", 0.62, 1.62, ("spreads", "away", "+1.5"), play_ok=True),
        _bet("ТБ 5.5", 0.66, 1.55, ("totals", "over", "5.5")),   # EV +2.3% < 8%
        _bet("Победа H", 0.80, 1.50, ("ml", "home")),            # EV +20% — не shadow
        lean,
    ])
    n = rb.record_shadow(db, v, "nhl", NOW)
    assert n == 3
    rows = db.execute("SELECT * FROM real_bets WHERE origin='shadow'").fetchall()
    assert len(rows) == 3
    assert any(r["ev"] < 0 and r["market"] == "totals" and r["side"] == "under"
               for r in rows)                       # «не брать» сохранён
    assert all(r["stake_pct"] == 0 and r["pnl"] in (0, None) for r in rows)
    assert all(r["note"] == "shadow: не для ставки" for r in rows)
    # дедуп: повторный хук не дублирует
    assert rb.record_shadow(db, v, "nhl", NOW) == 0
    db.close()


def test_settle_closes_shadow_with_clv(tmp_path):
    from footy import advice_journal as aj, hockey_journal as hj
    db = aj.connect(str(tmp_path / "st.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(rb.SCHEMA)
    rb._migrate_origin(db)
    bid = rb.add_bet(db, date=DAY, sport="nhl", match="H vs A", market="spreads",
                     side="away", point="+1.5", stake_pct=0, odds=1.62,
                     fair_prob=0.62, origin="shadow", note="shadow: не для ставки")
    db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
               "VALUES (77, 2, 2, 'REG')")
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 77, 'H', 'A', ?)",
               (DAY + "T18:00:00+00:00", DAY + "T20:00:00Z"))
    # closing для не-ml рынков тянется из честной линии последнего снимка до старта
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
               "fair, best) VALUES (1, 77, 'spreads', 'away', '+1.5', 0.60, 1.7)")
    db.commit()
    out = settle_loop.evening_settle(db, now=NOW)
    row = db.execute("SELECT * FROM real_bets WHERE id=?", (bid,)).fetchone()
    assert row["actual_result"] == "won"      # фора +1.5 при ничьей заходит
    assert row["pnl"] == 0                    # stake=0 — банк не тронут
    assert row["clv"] is not None
    assert any(s["id"] == bid for s in out["real_settled"])
    db.close()


def test_morning_shadow_block_without_pnl(tmp_path):
    db = rb.connect(str(tmp_path / "m.db"))
    for i, res in enumerate(("won", "lost")):
        bid = rb.add_bet(db, date=DAY, sport="nhl", match=f"H{i} vs A{i}",
                         market="totals", side="over", point="5.5", stake_pct=0,
                         odds=1.55, fair_prob=0.66, origin="shadow")
        rb.settle_bet(db, bid, res, now=NOW, closing=1.5)
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    sh = rep["shadow"]
    assert sh["n"] == 2 and sh["won"] == 1 and sh["winrate"] == 0.5
    assert sh["avg_clv"] is not None
    text = settle_loop.render_report(rep)
    assert "👁️ Shadow (аналитика): 2 ставок, 1 зашло (50%)" in text
    assert "Без P&L: stake=0" in text
    assert rep["real"] == []                  # shadow не попадает в реальный блок
    db.close()


def test_shadow_report_endpoint(tmp_path):
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from footy.web import make_handler
    path = str(tmp_path / "e.db")
    db = rb.connect(path)
    rb.add_bet(db, date=DAY, sport="nhl", match="H vs A", market="ml", side="home",
               stake_pct=0, odds=1.9, fair_prob=0.6, origin="shadow")
    db.close()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(None))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + f"/api/shadow-report?days=7&db={path}",
                                    timeout=5) as r:
            d = json.load(r)
        assert d["n"] == 1 and d["rows"][0]["origin"] == "shadow"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_bank_aggregates_ignore_shadow(tmp_path):
    db = rb.connect(str(tmp_path / "b.db"))
    s = rb.add_bet(db, date=DAY, sport="nhl", match="S vs B", market="ml",
                   side="home", stake_pct=0.01, odds=1.9, fair_prob=0.6)
    rb.settle_bet(db, s, "won", now=NOW, closing=1.8)
    sh = rb.add_bet(db, date=DAY, sport="nhl", match="H vs A", market="ml",
                  side="home", stake_pct=0, odds=1.9, fair_prob=0.6,
                  origin="shadow")
    rb.settle_bet(db, sh, "lost", now=NOW, closing=1.8)
    st = rb.stats(db, days=30, now=NOW)
    assert st["total"]["n"] == 1              # только strategy
    assert st["total"]["pnl_pct"] > 0         # минус shadow не портит банк
    clv = rb.clv_metrics(db, now=NOW)
    assert clv["d7"]["total"]["n"] == 1
    assert "shadow" not in rb.render_list(db)
    # origin по умолчанию — strategy (регрессия старых записей)
    row = db.execute("SELECT origin FROM real_bets WHERE id=?", (s,)).fetchone()
    assert row["origin"] == "strategy"
    db.close()
