"""Минимальный кэф премиума 1.25 (18.12): микро-кэфы 1.09–1.12 не проходят
премиум/пре-премиум (premium_decide, _premium_sgp, зеркало _premium_board),
но остаются допустимыми для одинаров «Песка» и ordinary preliminary."""
import json
from datetime import datetime, timedelta, timezone

from footy import dashboard, model_audit as ma, preliminary_picks as pp, vbank

NOW = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)   # T-40 мин — в окне сверки


def _cand(db, home, away, bet, padj, price, ko=None, conf=True, sport="hockey"):
    ko = ko or (NOW + timedelta(minutes=40)).isoformat()
    ref = json.dumps({"k": "us", "conf": conf}) if sport == "hockey" else "{}"
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, sport.upper(), home, away, bet, "goals", sport, padj, padj,
                price, "pari", padj * price - 1, ref, NOW.isoformat()))
    db.commit()


def test_micro_odds_rejected_even_high_p(tmp_path):
    """p=0.93 @1.09: шанс и min_price проходят, но кэф < 1.25 → не премиум."""
    db = vbank.connect(str(tmp_path / "m.db"))
    _cand(db, "H", "A", "ТБ 3.5 (осн. время)", 0.93, 1.09)
    assert vbank.premium_decide(db, NOW) == 0
    assert db.execute("SELECT COUNT(*) FROM coupons").fetchone()[0] == 0
    # пре-премиум зеркало: нога не премиум, причина в антилисте
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    db2 = vbank.connect(str(tmp_path / "m2.db"))
    _cand(db2, "H", "A", "ТБ 3.5 (осн. время)", 0.93, 1.09, ko=ko)
    b = dashboard._premium_board(db2, ma.rules(db2))
    leg = b["windows"][0]["legs"][0]
    assert leg["premium"] is False
    anti = "\n".join(b["anti"])
    assert "кэф 1.09 < 1.25" in anti and "микро-кэф не для премиума" in anti
    assert b["candidate"] is None and b["sgp"] == []


def test_value_leg_passes(tmp_path):
    """p=0.80 @1.30 (честный ~1.27): гейт премиума проходит (кэф ≥ 1.25,
    цена ≥ min_price). Ставка при @1.30 не выходит из-за де-байаса верхнего
    бакета (0.80 → 0.77, EV +0.1% → ¼ Келли < MIN_STAKE): placement-кейс
    взят @1.35 (EV после де-байаса +3.95%) — Келли/стейк не менялись."""
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    db = vbank.connect(str(tmp_path / "v.db"))
    _cand(db, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.30, ko=ko)
    b = dashboard._premium_board(db, ma.rules(db))
    assert b["windows"][0]["legs"][0]["premium"] is True
    db2 = vbank.connect(str(tmp_path / "v2.db"))
    _cand(db2, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.35)
    assert vbank.premium_decide(db2, NOW) == 1
    c = db2.execute("SELECT note, price FROM coupons").fetchone()
    assert c["note"] == "premium" and abs(c["price"] - 1.35) < 1e-9


def test_no_edge_rejected(tmp_path):
    """p=0.78 @1.28: implied 78%, EV ≈ −0.2% и цена ниже min_price(0.78)=1.30."""
    db = vbank.connect(str(tmp_path / "n.db"))
    _cand(db, "H", "A", "ТБ 4.5 (осн. время)", 0.78, 1.28)
    assert vbank.premium_decide(db, NOW) == 0


def test_odds_boundary_125(tmp_path):
    """Граница кэфа: 1.25 проходит, 1.24 — нет. p=0.84: min_price=1.21,
    после де-байаса 0.81 → EV @1.25 = +1.25% (стейк жизнеспособен)."""
    db = vbank.connect(str(tmp_path / "b1.db"))
    _cand(db, "H", "A", "ТБ 4.5 (осн. время)", 0.84, 1.25)
    assert vbank.premium_decide(db, NOW) == 1
    db2 = vbank.connect(str(tmp_path / "b2.db"))
    _cand(db2, "H", "A", "ТБ 4.5 (осн. время)", 0.84, 1.24)
    assert vbank.premium_decide(db2, NOW) == 0


def test_sgp_micro_odds_forbidden(tmp_path):
    """Same-game пара микро-кэфов с записанным joint — всё равно не ставится."""
    db = vbank.connect(str(tmp_path / "s.db"))
    _cand(db, "H", "A", "ТБ 3.5 (осн. время)", 0.93, 1.09)
    _cand(db, "H", "A", "ТБ 4 (осн. время)", 0.91, 1.11)
    vbank._store_joint(db, NOW.date().isoformat(), "H", "A",
                       "ТБ 3.5 (осн. время)", "ТБ 4 (осн. время)", 0.73)
    rows = [dict(r) for r in db.execute("SELECT * FROM vbank_cands")]
    assert vbank._premium_sgp(db, rows) == 0
    assert vbank.premium_decide(db, NOW) == 0


def test_configurable_threshold(tmp_path, monkeypatch):
    """Порог настраиваемый: подняли до 1.50 — нога @1.30 выпадает."""
    db = vbank.connect(str(tmp_path / "c.db"))
    _cand(db, "H", "A", "ТБ 4.5 (осн. время)", 0.82, 1.30)
    monkeypatch.setattr(vbank, "PREMIUM_MIN_ODDS", 1.50)
    assert vbank.premium_decide(db, NOW) == 0


def test_sandbox_micro_odds_gated(tmp_path):
    """С 19.12/20.12: песочница не берёт кэф ниже sport-specific пола
    (NHL 1.4, остальные 1.3) даже при EV ≥ порога: p=0.95 @1.12 отклонён;
    @1.50 с EV +8% (NHL) — проходит; padj < 0.80, чтобы не задеть премиум."""
    db = vbank.connect(str(tmp_path / "p.db"))
    _cand(db, "H", "A", "ТБ 3.5 (осн. время)", 0.95, 1.12)
    assert vbank.decide(db, NOW) == 0
    _cand(db, "H2", "A2", "ТБ 3.5 (осн. время)", 1.08 / 1.5, 1.5)
    assert vbank.decide(db, NOW) == 1
    c = db.execute("SELECT note, price FROM coupons WHERE note='single'").fetchone()
    assert c is not None and abs(c["price"] - 1.5) < 1e-9


def test_preliminary_micro_odds_unchanged(tmp_path):
    """Регрессия: ordinary preliminary собирает микро-кэф ноги (порог 68%,
    без фильтра кэфа); в render — справочная строка про премиум-контур."""
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    start = (PNOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (3, ?, 9, 'Микро', 'Кэф', ?)", (PNOW.isoformat(), start))
    db.execute("INSERT INTO nhl_lines VALUES (3, 9, 'ml', 'home', '', .93, 1.09, 1.09)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (3, 9, 'Победа Микро с ОТ', 'ml', 'home', "
               "'', 1.09, .93, .93, .0137, '')")
    db.commit()
    picks = pp.collect_picks(db, now=PNOW)
    micro = next(p for p in picks if p["home"] == "Микро")
    assert micro["price"] == 1.09 and micro["prob"] >= pp.MIN_PROB
    text = pp.render(picks)
    assert "Премиум-контур" in text and "кэф ≥ 1.25" in text
