"""Периодные рынки исключены из премиум-отбора до калибровки модели (19.12);
справка, бэктест и песочница их не теряют."""
import json
from datetime import datetime, timedelta, timezone

from footy import dashboard, model_audit as ma, vbank

NOW = datetime(2026, 12, 19, 19, 20, tzinfo=timezone.utc)   # T-40 — в окне


def _cand(db, bet, padj, price, market=None, key=None, ko=None, sport="hockey"):
    ko = ko or (NOW + timedelta(minutes=40)).isoformat()
    ref = {"k": "extra" if market else "us", "conf": True}
    if market:
        ref["market"] = market
    if key:
        ref["key"] = key
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'ru')",
               (ko[:10], ko, sport.upper(), "H", "A", bet, "totals", sport, padj, padj,
                price, "pari", padj * price - 1, json.dumps(ref), NOW.isoformat()))
    db.commit()


def test_period_market_not_premium(tmp_path):
    db = vbank.connect(str(tmp_path / "p.db"))
    _cand(db, "ТБ 1.5 (1-й период)", 0.90, 1.50, market="totals_p1")
    assert vbank.premium_decide(db, NOW) == 0
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    db2 = vbank.connect(str(tmp_path / "p2.db"))
    _cand(db2, "ТБ 1.5 (1-й период)", 0.90, 1.50, market="totals_p1", ko=ko)
    b = dashboard._premium_board(db2, ma.rules(db2))
    leg = b["windows"][0]["legs"][0]
    assert leg["premium"] is False and leg["is_period_market"] is True
    assert "периодный рынок — не для премиума" in "\n".join(b["anti"])


def test_main_market_still_premium(tmp_path):
    db = vbank.connect(str(tmp_path / "m.db"))
    _cand(db, "ТБ 5.5 (осн. время)", 0.90, 1.50, market="totals")
    assert vbank.premium_decide(db, NOW) == 1
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    db2 = vbank.connect(str(tmp_path / "m2.db"))
    _cand(db2, "ТБ 5.5 (осн. время)", 0.90, 1.50, market="totals", ko=ko)
    leg = dashboard._premium_board(db2, ma.rules(db2))["windows"][0]["legs"][0]
    assert leg["premium"] is True and leg["is_period_market"] is False


def test_period_by_label_and_key(tmp_path):
    db = vbank.connect(str(tmp_path / "k.db"))
    _cand(db, "ТБ 1.5 (1-й период)", 0.90, 1.50, key=["ptot", "over", "1.5"])
    assert vbank.premium_decide(db, NOW) == 0
    assert vbank.is_period_market("", "Фора H -1.5 (2-я половина)") is True
    assert vbank.is_period_market("spreads_h1") is True
    assert vbank.is_period_market("totals_q3") is True
    assert vbank.is_period_market("totals", "ТБ 5.5 (осн. время)") is False


def test_sgp_period_forbidden(tmp_path):
    db = vbank.connect(str(tmp_path / "s.db"))
    _cand(db, "ТБ 1.5 (1-й период)", 0.90, 1.50, market="totals_p1")
    _cand(db, "ТБ 2.5 (1-й период)", 0.85, 1.60, market="totals_p1")
    vbank._store_joint(db, NOW.date().isoformat(), "H", "A",
                       "ТБ 1.5 (1-й период)", "ТБ 2.5 (1-й период)", 0.75)
    rows = [dict(r) for r in db.execute("SELECT * FROM vbank_cands")]
    assert vbank._premium_sgp(db, rows) == 0


def test_sandbox_period_unchanged(tmp_path):
    """Регрессия: ordinary «Песок» периодные ноги принимает по EV."""
    db = vbank.connect(str(tmp_path / "o.db"))
    _cand(db, "ТБ 1.5 (1-й период)", 0.90, 1.50, market="totals_p1")
    assert vbank.decide(db, NOW) >= 1
    c = db.execute("SELECT note, price FROM coupons WHERE note='single'").fetchone()
    assert c is not None and abs(c["price"] - 1.50) < 1e-9


def test_html_period_badge():
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "⏱️ периодный — не для премиума" in html
    assert "l.is_period_market" in html


def test_preliminary_period_badge_display_only(tmp_path):
    """Периодная нога остаётся в справке preliminary (бот/дашборд) с серым
    бейджем и полем is_period_market; EV/prob не меняются, нога не фильтруется."""
    from datetime import timedelta
    from footy import preliminary_picks as pp
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    start = (PNOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, "
               "point, fair, ru, ev, home, away, start) VALUES ('basketball', 'hN', "
               "?, 'totals_h1', 'over', '109.5', .72, 1.5, .08, 'Бостон', 'Майами', ?)",
               (PNOW.isoformat(), start))
    db.commit()
    legs = pp.collect_picks(db, sport="nba", now=PNOW)
    leg = next(p for p in legs if p["market"] == "totals_h1")
    assert leg["is_period_market"] is True
    assert abs(leg["ev"] - (leg["prob"] * leg["price"] - 1)) < 1e-9   # EV не тронут
    assert next(p for p in legs if p["market"] == "ml")["is_period_market"] is False
    assert "⏱️ периодный — не для премиума" in pp.render(legs)
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "p.is_period_market" in html
    db.close()
