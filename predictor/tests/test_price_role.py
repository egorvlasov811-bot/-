"""Ценовые роли ног (спека 21.12, display-only): 🧩клей 1.20–1.58,
💪несущая 1.40–2.15 при EV≥+6%, иначе пусто; пересечение зон — клей
приоритетнее (if/elif спеки). Роль показывается после цены в отчётах;
гейты отбора (decide/premium/коридоры) не зависят от роли."""
from datetime import datetime, timezone

from footy import advice_journal as aj, preliminary_picks as pp
from footy import settle_loop, vbank

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"


def test_role_boundaries():
    assert vbank.get_price_role(1.38, 0.184) == "🧩клей"
    assert vbank.get_price_role(1.65, 0.07) == "💪несущая"
    assert vbank.get_price_role(1.10, 0.10) == ""
    assert vbank.get_price_role(1.20, 0.0) == "🧩клей"
    assert vbank.get_price_role(1.58, 0.0) == "🧩клей"
    assert vbank.get_price_role(2.15, 0.06) == "💪несущая"
    assert vbank.get_price_role(2.16, 0.06) == ""
    assert vbank.get_price_role(1.65, 0.05) == ""      # EV ниже 6%
    assert vbank.get_price_role(1.65, None) == ""     # EV неизвестен
    assert vbank.get_price_role(1.45, 0.07) == "🧩клей"  # пересечение: клей
    assert vbank.get_price_role(None, 0.07) == ""


def test_payload_and_render_role_after_price(tmp_path):
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    legs = pp.collect_picks(db, now=PNOW)
    assert legs and all("price_role" in p for p in legs)
    p = next((x for x in legs if x["price"] and 1.20 <= x["price"] <= 1.58), legs[0])
    p["price"] = 1.38
    p["price_role"] = vbank.get_price_role(1.38, p["ev"])
    text = pp.render([p])
    assert "кэф Пари 1.38 🧩клей" in text
    db.close()


def test_morning_report_role_and_gates_untouched(tmp_path, monkeypatch):
    from footy import hockey_journal as hj, real_bets as rb
    db = aj.connect(str(tmp_path / "pr.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(rb.SCHEMA)
    db.executescript(vbank.SCHEMA)
    bid = rb.add_bet(db, date=DAY, sport="nhl", match="H vs A", market="ml",
                     side="home", point="", stake_pct=0.005, odds=1.38,
                     fair_prob=0.86)
    rb.settle_bet(db, bid, "won", now=NOW)
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["real"][0]["price_role"] == "🧩клей"
    assert "@1.38 (Пари) 🧩клей" in settle_loop.render_report(rep)
    # гейты не зависят от роли: decide/premium с подменённой ролью дают то же
    base_decide = vbank.decide(db, now=NOW)
    base_premium = vbank.premium_decide(db, now=NOW)
    monkeypatch.setattr(vbank, "get_price_role", lambda *a, **k: "💪несущая")
    assert vbank.decide(db, now=NOW) == base_decide
    assert vbank.premium_decide(db, now=NOW) == base_premium
    db.close()
