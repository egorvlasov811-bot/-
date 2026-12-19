"""Премиум и overconfidence — строго по цене Пари (src='ru' / prices.pari);
src='best' и line-shopped max RU — только справка best_price (18.12)."""
import json
from datetime import datetime, timedelta, timezone

from footy import dashboard, model_audit as ma, preliminary_picks as pp, vbank

NOW = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)   # T-40 — в окне


def _cand(db, home, away, bet, padj, price, src="ru", ko=None):
    ko = ko or (NOW + timedelta(minutes=40)).isoformat()
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "NHL", home, away, bet, "goals", "hockey", padj, padj,
                price, "pari" if src == "ru" else "best", padj * price - 1,
                json.dumps({"k": "us", "conf": True}), NOW.isoformat(), src))
    db.commit()


def test_premium_takes_ru_row_not_best(tmp_path):
    """ru 1.37 (EV +9.6%) против best 1.44 (EV +15.2%): премиум берёт ru."""
    db = vbank.connect(str(tmp_path / "r.db"))
    _cand(db, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.37, src="ru")
    _cand(db, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.44, src="best")
    assert vbank.premium_decide(db, NOW) == 1
    c = db.execute("SELECT price FROM coupons WHERE note='premium'").fetchone()
    assert abs(c["price"] - 1.37) < 1e-9
    leg = db.execute("SELECT price FROM picks WHERE source='bank'").fetchone()
    assert abs(leg["price"] - 1.37) < 1e-9
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    db2 = vbank.connect(str(tmp_path / "r2.db"))
    _cand(db2, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.37, src="ru", ko=ko)
    _cand(db2, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.44, src="best", ko=ko)
    b = dashboard._premium_board(db2, ma.rules(db2))
    leg = b["windows"][0]["legs"][0]
    assert leg["premium"] is True and leg["src"] == "ru"
    assert abs(leg["price"] - 1.37) < 1e-9 and abs(leg["best_price"] - 1.44) < 1e-9


def test_best_only_leg_not_premium(tmp_path):
    """Нога только с src='best' (Пари не дал цену) — не премиум."""
    db = vbank.connect(str(tmp_path / "b.db"))
    _cand(db, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.44, src="best")
    assert vbank.premium_decide(db, NOW) == 0
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    db2 = vbank.connect(str(tmp_path / "b2.db"))
    _cand(db2, "H", "A", "ТБ 4.5 (осн. время)", 0.80, 1.44, src="best", ko=ko)
    b = dashboard._premium_board(db2, ma.rules(db2))
    leg = b["windows"][0]["legs"][0]
    assert leg["premium"] is False
    assert "нет цены Пари" in "\n".join(b["anti"])


def test_overconfidence_uses_pari_implied(tmp_path):
    """модель 78%: Пари 1.40 (implied 71%) — не фильтр; 1.50 (67%) — фильтр;
    None — fail-open."""
    assert pp._overconfident(0.78, 1.40) is False
    assert pp._overconfident(0.78, 1.50) is True
    assert pp._overconfident(0.78, None) is False


def test_market_leg_ev_by_pari_and_best_reference(tmp_path):
    """NBA-нога рынка: EV по Пари 1.40 (+12%), max RU 1.60 — справка;
    при Пари 1.50 (implied 67% < 70%) overconfidence снимает валуй."""
    from footy import basketball_journal as bj
    db = bj.connect(str(tmp_path / "m.db"))
    start = (NOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO nba_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 1, 'Бостон', 'Майами', ?)", (NOW.isoformat(), start))

    def extra(point, pari, ru):
        db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, "
                   "point, fair, ru, ev, home, away, start, prices, best_book) "
                   "VALUES ('basketball', 'x', ?, 'totals_h1', 'over', ?, 0.80, ?, ?, "
                   "'Бостон', 'Майами', ?, ?, 'fonbet')",
                   (NOW.isoformat(), point, ru, 0.8 * ru - 1, start,
                    json.dumps({"pari": pari, "fonbet": ru})))
    extra("219.5", 1.40, 1.60)
    db.commit()
    legs = pp.collect_picks(db, sport="nba", now=NOW)
    leg = next(p for p in legs if p["source"] == "market")
    assert abs(leg["price"] - 1.40) < 1e-9 and abs(leg["best_price"] - 1.60) < 1e-9
    assert abs(leg["ev"] - 0.12) < 1e-9 and leg["is_value"] is True
    db.execute("DELETE FROM extra_lines")
    extra("219.5", 1.50, 1.60)
    db.commit()
    leg = next(p for p in pp.collect_picks(db, sport="nba", now=NOW)
               if p["source"] == "market")
    assert leg["is_value"] is False          # overconfidence по implied Пари
    text = pp.render([leg])
    assert "кэф Пари 1.50" in text and "лучшая 1.60" in text


def test_ordinary_vbank_best_src_unchanged(tmp_path):
    """Регрессия: ordinary «Песок» (vbank.decide) src='best' по-прежнему берёт
    (кэф 1.35 ≥ SAND_MIN_ODDS: EV +6.4% ≥ MIN_EV 0.05); источник цены не ru-only."""
    db = vbank.connect(str(tmp_path / "o.db"))
    _cand(db, "H", "A", "ТБ 3.5 (осн. время)", 1.064 / 1.35, 1.35, src="best")
    assert vbank.decide(db, NOW) >= 1
    c = db.execute("SELECT price FROM coupons WHERE note='single'").fetchone()
    assert abs(c["price"] - 1.35) < 1e-9


def test_journal_leg_pari_only(tmp_path):
    """Регрессия+фикс: journal-нога без lines.ru (Пари) не показывается,
    с ru — EV по ru, best зарубежный — справка."""
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    legs = pp.collect_picks(db, now=PNOW)
    col = next(p for p in legs if p["home"] == "Колорадо" and p["source"] == "journal")
    assert abs(col["price"] - 1.5) < 1e-9 and col["best_price"] == 1.5
    db.execute("UPDATE nhl_lines SET ru=NULL WHERE snapshot_id=1 AND market='ml'")
    db.commit()
    assert not [p for p in pp.collect_picks(db, now=PNOW)
                if p["home"] == "Колорадо" and p["source"] == "journal"
                and p["market"] == "ml"]
