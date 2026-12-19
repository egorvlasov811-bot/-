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
    """«Песок»: фильтр EV ≥3% / edge ≥3 п.п. / шанс ≥60% — каждый прошедший
    матч получает одинар (экспресс остаётся запасным путём при малом банке)."""
    db = vbank.connect(str(tmp_path / "b.db"))
    _cand(db, "A", "ТБ (2.5)", 0.65, 1.75)     # +13.75% — одинар
    _cand(db, "C", "П1", 0.70, 1.55)           # +8.5% — одинар
    _cand(db, "D", "ТБ (1.5)", 0.80, 1.35)     # +8% — одинар
    _cand(db, "E", "1X", 0.75, 1.45)           # +8.75% — одинар
    _cand(db, "F", "ТБ (1.5)", 0.85, 1.30)     # +10.5% — одинар
    _cand(db, "G", "П2", 0.55, 2.20)           # шанс <60% — не берём
    _cand(db, "K", "12", 0.80, 1.28)           # EV +2.4% < 3% — не берём
    assert vbank.decide(db, NOW) == 5          # 5 одинаров
    cs = db.execute("SELECT note, stake, price FROM coupons WHERE source='bank'").fetchall()
    kinds = sorted(c["note"] for c in cs)
    assert kinds == ["single"] * 5
    st = vbank.state(db)
    assert all(c["stake"] <= vbank.SINGLE_MAX_SHARE * vbank.START for c in cs)
    assert all(c["stake"] == 70.0 for c in cs)         # жёсткий потолок 0.7% от 10 000
    assert st["locked"] == sum(c["stake"] for c in cs)
    assert vbank.decide(db, NOW) == 0                  # один матч — одна ставка
    # премиум вне окна сверки (T-60…T-10) не ставит
    assert vbank.premium_decide(db, NOW) == 0


def test_express_cap_and_no_stop_after_two_losses(tmp_path):
    """Экспресс банка ≤0.5% (двойник) / ≤0.3% (тройник); 2 луза подряд НЕ
    останавливают банк — СТОП действует только в value-контуре."""
    db = vbank.connect(str(tmp_path / "b.db"))
    _cand(db, "A", "П1", 0.70, 1.60)                   # +12%
    _cand(db, "B", "П1", 0.65, 1.70)                   # +10.5% — в одинар тоже берётся
    assert vbank.decide(db, NOW) == 2
    cs = db.execute("SELECT id, stake FROM coupons WHERE source='bank' AND note='single'").fetchall()
    assert [c["stake"] for c in cs] == [70.0, 70.0]
    # вручную добавим проигранный экспресс (ноги без _sand_ok одинара)
    db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
               "VALUES (?, 'bank', 50.0, 3.5, 'express')", (NOW.isoformat(),))
    cid = db.execute("SELECT MAX(id) FROM coupons").fetchone()[0]
    for h in ("E1", "E2"):
        picks.add_pick(db, source="bank", coupon_id=cid, home=h, away=h + " B",
                       kickoff="2026-10-24T18:00:00Z", bet="П1", prob=0.6, price=1.8)
    db.execute("UPDATE coupons SET result=0.0, payout=0.0, settled_at=? WHERE id=?",
               (NOW.isoformat(), cid))
    db.execute("UPDATE coupons SET result=0.0, payout=0.0, settled_at=? "
               "WHERE id=(SELECT MIN(id) FROM coupons)", (NOW.isoformat(),))
    db.commit()
    _cand(db, "New", "П1", 0.80, 1.60)
    assert vbank.decide(db, NOW) == 1                  # после 2 лузов банк продолжает ставить
    # потолки экспрессов банка: двойник ≤0.5% (50 ₽), тройник ≤0.3% (30 ₽)
    from footy import express as ex
    p2, k2 = 0.66 * 0.68, 1.60 * 1.65
    assert vbank.stake_for(p2, k2, 10000, 10000, cap=ex.express_stake_cap(2)) == 50.0
    assert vbank.stake_for(p2 * 0.65, k2 * 1.60, 10000, 10000,
                           cap=ex.express_stake_cap(3)) == 30.0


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
           "price, book, ev) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(day, home, away, bet, src) "
           "DO UPDATE SET price=excluded.price, ev=excluded.ev WHERE used=0")
    row = ["2026-10-24", "2026-10-24T18:00:00Z", "PL", "A", "B", "П1", "outcome", 0.6, 0.6]
    db.execute(sql, row + [1.65, "pari", -0.01])
    db.execute(sql, row + [1.80, "pari", 0.08])
    assert db.execute("SELECT price FROM vbank_cands").fetchone()[0] == 1.80


def test_us_prefers_best_price(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("FOOTY_BANK", "1")
    db = vbank.connect(str(tmp_path / "b.db"))
    g = SimpleNamespace(home="Colorado Avalanche", away="Tampa Bay Lightning",
                        start="2099-10-24T01:00:00Z")
    good = SimpleNamespace(label="ТБ 5.5", prob=0.62, best=2.15, avg=1.85, ru=1.95,
                           ru_book="pari")                                     # Пари: +21%
    thin = SimpleNamespace(label="ТМ 5.5", prob=0.50, best=2.10, avg=1.85, ru=1.85,
                           ru_book="pari")                                     # −7.5%
    none = SimpleNamespace(label="ТБ 6.5", prob=0.55, best=2.3, avg=2.2, ru=None, ru_book="")
    for b, k in ((good, ("totals", "over", "5.5")), (thin, ("totals", "under", "5.5")),
                 (none, ("totals", "over", "6.5"))):
        b.key = k
    pin = {"pinnacle": {"totals": {"5.5": {"over": 1.8, "under": 2.0}}}}
    v = SimpleNamespace(game=g, bets=[good, thin, none], per_book=pin)
    assert vbank.record_us("hockey", v, db) == 0          # вратари не известны — ждём
    gk = SimpleNamespace(name="A", confirmed=True)
    v.goalies = (gk, SimpleNamespace(name="B", confirmed=True))
    assert vbank.record_us("hockey", v, db) == 1
    off = SimpleNamespace(label="ТБ 7.5", prob=0.55, ru=2.5, ru_book="pari", key=("totals", "over", "7.5"))
    assert vbank.record_us("hockey", SimpleNamespace(game=SimpleNamespace(
        home="X", away="Y", start="2099-10-24T01:00:00Z"), bets=[off], per_book=pin), db) == 0
    r = db.execute("SELECT sport, bet, price FROM picks WHERE source='bank'").fetchone()
    # банк берёт лучшую цену контор (best), когда она есть; Пари-кандидат тоже записан
    assert (r["sport"], r["bet"], r["price"]) == ("hockey", "ТБ 5.5", 2.15)
    n = db.execute("SELECT COUNT(*) FROM vbank_cands WHERE bet='ТБ 5.5'").fetchone()[0]
    assert n == 2                              # 'ru' и 'best' рядом


def test_pari_us_parsing():
    from footy.data.rubk import parse_us
    data = {"sports": [{"id": 2}, {"id": 3}, {"id": 11781, "parentId": 2, "name": "НХЛ. Регулярный сезон"},
                       {"id": 12071, "parentId": 3, "name": "НБА. Регулярный сезон"},
                       {"id": 99, "parentId": 2, "name": "NHL 27. Esports"}],
            "events": [{"id": 1, "level": 1, "place": "line", "sportId": 11781, "kind": 1,
                        "team1": "Колорадо", "team2": "Тампа-Бэй", "startTime": 1792803600},
                       {"id": 2, "level": 1, "place": "line", "sportId": 12071, "kind": 1,
                        "team1": "Милуоки", "team2": "Чикаго", "startTime": 1792785600},
                       {"id": 3, "level": 1, "place": "line", "sportId": 99, "kind": 1,
                        "team1": "A", "team2": "B", "startTime": 1792785600}],
            "customFactors": [
                {"e": 1, "factors": [{"f": 7035, "v": 1.8}, {"f": 7036, "v": 2.0},
                                     {"f": 921, "v": 2.3}, {"f": 923, "v": 2.6},
                                     {"f": 930, "v": 2.25, "pt": "6.5"}, {"f": 931, "v": 1.65, "pt": "6.5"},
                                     {"f": 1736, "v": 1.6, "pt": "5.5"}, {"f": 1737, "v": 2.25, "pt": "5.5"},
                                     {"f": 1569, "v": 2.8, "pt": "-1.5"}, {"f": 1572, "v": 1.4, "pt": "+1.5"},
                                     {"f": 989, "v": 3.6, "pt": "-2"}]},
                {"e": 2, "factors": [{"f": 921, "v": 1.85}, {"f": 923, "v": 1.95},
                                     {"f": 930, "v": 1.87, "pt": "238.5"}, {"f": 931, "v": 1.93, "pt": "238.5"},
                                     {"f": 1677, "v": 2.0, "pt": "-2.5"}, {"f": 1678, "v": 1.72, "pt": "+2.5"}]},
                {"e": 3, "factors": [{"f": 921, "v": 1.5}, {"f": 923, "v": 2.5}]}]}
    us = parse_us(data)
    h, = us["hockey"]
    assert h.odds["ml"] == {"home": 1.8, "away": 2.0}             # победа с ОТ, не 1X2 осн. времени
    assert "6.5" not in h.odds["totals"] and h.odds["totals"]["5.5"]["over"] == 1.6
    assert h.odds["spreads"] == {"home": {"-1.5": 2.8}, "away": {"1.5": 1.4}}
    b, = us["basketball"]
    assert b.odds["ml"]["home"] == 1.85 and b.odds["spreads"]["away"]["2.5"] == 1.72


def test_us_ru_attach():
    from types import SimpleNamespace
    from footy import us_ru

    class RB:
        def us_prices(self, *a):
            return {"pari": {"ml": {"home": 1.9}, "totals": {"5.5": {"over": 1.7}},
                             "spreads": {"away": {"1.5": 1.45}}}}
    bets = [SimpleNamespace(label="Победа A (с ОТ)", prob=0.55, key=("ml", "home"), ru=None, ru_book=""),
            SimpleNamespace(label="ТБ 5.5", prob=0.57, key=("totals", "over", "5.5"), ru=None, ru_book=""),
            SimpleNamespace(label="Фора B +1.5", prob=0.68, key=("spreads", "away", "1.5"), ru=None, ru_book="")]
    pin = {"ml": {"home": 1.8}, "totals": {"5.5": {"over": 1.8}}, "spreads": {"away": {"1.5": 1.5}}}
    v = SimpleNamespace(game=SimpleNamespace(home="A", away="B", start="2026-10-24T01:00:00Z"),
                        bets=bets, per_book={"pinnacle": pin})
    assert us_ru.attach(v, "hockey", RB()) == 3
    assert [b.ru for b in bets] == [1.9, 1.7, 1.45]
    assert "✅ Победа A (с ОТ) — Пари 1.90" in "\n".join(us_ru.lines(v))


def _pcand(db, home, away, padj, price, sport="hockey", day="2026-12-16", conf=True):
    import json as j
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,"
               "'pari', 0.05, ?, '2026-12-15T00:00:00+00:00')",
               (day, day + "T20:00:00Z", sport.upper(), home, away, f"ставка {home}",
                "team", sport, padj, padj, price,
                j.dumps({"k": "us", "conf": conf})))
    db.commit()


def test_premium_picks_double_from_high_prob_legs(tmp_path):
    """Премиум: ноги от 75% → двойник из двух лучших разных матчей, сумма ¼ Келли."""
    from footy import vbank
    db = vbank.connect(str(tmp_path / "v.db"))
    _pcand(db, "H1", "A1", 0.85, 1.25)
    _pcand(db, "H2", "A2", 0.82, 1.28)
    _pcand(db, "H3", "A3", 0.60, 2.10)            # ниже 75% — не берём
    now = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)   # T-40 мин — в окне сверки
    assert vbank.premium_decide(db, now) == 1
    st = vbank.premium_state(db)
    assert len(st["pending"]) == 1
    stake = st["pending"][0]["stake"]
    assert vbank.MIN_STAKE <= stake <= 0.005 * vbank.PREMIUM_START   # ¼ Келли, потолок 0.5%
    n_legs = db.execute("SELECT COUNT(*) FROM picks WHERE source='bank' AND status='PREMIUM'").fetchone()[0]
    assert n_legs == 2                                                # двойник
    assert vbank.premium_decide(db, now) == 0     # на матчи уже есть премиум-ставки
    # основной банк премиум не трогает
    assert vbank.state(db)["bank"] == vbank.START


def test_premium_threshold_80_boundary(tmp_path):
    """Порог премиума 80% (18.12 вечер, днём был 0.75): p=0.81 попадает,
    p=0.79 — нет."""
    from footy import vbank
    now = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)   # T-40 мин — в окне
    db = vbank.connect(str(tmp_path / "p81.db"))
    _pcand(db, "H1", "A1", 0.81, 1.35)     # цена ≥ min_price(0.81)=1.25, кэф ≥ 1.25
    assert vbank.premium_decide(db, now) == 1
    db2 = vbank.connect(str(tmp_path / "p79.db"))
    _pcand(db2, "H1", "A1", 0.79, 1.40)    # EV +10.6%, но p < 80%
    assert vbank.premium_decide(db2, now) == 0


def test_premium_single_when_only_one_leg(tmp_path):
    from footy import vbank
    db = vbank.connect(str(tmp_path / "v.db"))
    _pcand(db, "H1", "A1", 0.90, 1.30)   # кэф ≥ 1.25 (PREMIUM_MIN_ODDS с 18.12)
    now = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)   # T-40 мин — в окне сверки
    assert vbank.premium_decide(db, now) == 1
    n_legs = db.execute("SELECT COUNT(*) FROM picks WHERE source='bank' AND status='PREMIUM'").fetchone()[0]
    assert n_legs == 1                                                # одинар


def test_premium_no_stop_after_two_losses(tmp_path):
    """Премиум — виртуальный контур: 2 луза подряд не блокируют новые ставки."""
    from footy import vbank
    db = vbank.connect(str(tmp_path / "v.db"))
    now = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)   # T-40 мин — в окне сверки
    for i in (1, 2):
        _pcand(db, f"H{i}", f"A{i}", 0.85, 1.25)
        assert vbank.premium_decide(db, now) == 1
        db.execute("UPDATE coupons SET result=0.0, payout=0.0, settled_at=? "
                   "WHERE note='premium' AND result IS NULL", (now.isoformat(),))
        db.commit()
    _pcand(db, "H3", "A3", 0.88, 1.28)   # кэф ≥ 1.25 (PREMIUM_MIN_ODDS с 18.12)
    assert vbank.premium_decide(db, now) == 1          # СТОП после 2 лузов не действует


def _sgcands(db, home, away, legs, sport="hockey", day="2026-12-16"):
    """Кандидаты одного матча с EV < 3% (не проходят «Песок»-одинар → rest)."""
    import json as j
    for bet, padj, price in legs:
        db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
                   "sport, prob, padj, price, book, ev, ref, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,"
                   "'pari', ?, ?, '2026-12-15T00:00:00+00:00')",
                   (day, day + "T20:00:00Z", sport.upper(), home, away, bet, "team",
                    sport, padj, padj, price, padj * price - 1,
                    j.dumps({"k": "us", "conf": True})))
    db.commit()


SG_NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)


def test_same_game_double_uses_joint(tmp_path):
    """Same-game двойник НХЛ: наивное перемножение даёт EV < 6%, joint из
    матрицы (положительная корреляция) — ≥ 6% → экспресс ставится по joint."""
    db = vbank.connect(str(tmp_path / "sg.db"))
    _sgcands(db, "H", "A", [("П1", 0.65, 1.55), ("ТБ 5.5", 0.62, 1.62)])
    assert vbank.decide(db, SG_NOW) == 0               # без joint same-game запрещён
    vbank._store_joint(db, "2026-12-16", "H", "A", "П1", "ТБ 5.5", 0.45)
    assert vbank.decide(db, SG_NOW) == 1
    c = db.execute("SELECT stake, price FROM coupons WHERE note='sgp'").fetchone()
    assert abs(c["price"] - 1.55 * 1.62) < 0.01
    # ¼ Келли по joint: (0.45·2.511−1)/(2.511−1)·0.25·10000 ≈ 215 → потолок 0.5% = 50
    assert c["stake"] == 50.0
    homes = {r["home"] for r in db.execute("SELECT home FROM picks WHERE source='bank'")}
    assert homes == {"H"}                              # обе ноги одного матча


def test_same_game_nba_forbidden(tmp_path):
    """НБА: joint-модели нет — same-game комбо запрещено даже при плюсовом
    наивном EV (ноги по отдельности «Песок» не проходят)."""
    db = vbank.connect(str(tmp_path / "nba.db"))
    _sgcands(db, "H", "A", [("П1", 0.65, 1.58), ("ТБ 200.5", 0.65, 1.58)],
             sport="basketball")
    # наивный EV = (1.027)^2 − 1 ≈ +5.5% ≥ 3%, но перемножать нельзя;
    # ноги по отдельности +2.7% < 3% — одинаров нет
    assert vbank.decide(db, SG_NOW) == 0
    assert db.execute("SELECT COUNT(*) FROM coupons").fetchone()[0] == 0


def test_decide_groups_by_match_not_day(tmp_path):
    """Группировка по матчу: без joint same-game запрещён; с joint — по
    двойнику на матч (ноги одного матча), а не кросс-матч смесь."""
    db = vbank.connect(str(tmp_path / "cm.db"))
    _sgcands(db, "H1", "A1", [("П1", 0.65, 1.58), ("ТБ 5.5", 0.64, 1.58)])
    _sgcands(db, "H2", "A2", [("П1", 0.66, 1.55), ("ТБ 5.5", 0.60, 1.68)])
    assert vbank.decide(db, SG_NOW) == 0               # без joint same-game запрещён
    vbank._store_joint(db, "2026-12-16", "H1", "A1", "П1", "ТБ 5.5", 0.45)
    vbank._store_joint(db, "2026-12-16", "H2", "A2", "П1", "ТБ 5.5", 0.44)
    assert vbank.decide(db, SG_NOW) == 2               # по двойнику на матч
    for cid, in db.execute("SELECT id FROM coupons WHERE note='sgp'").fetchall():
        hs = {r["home"] for r in db.execute(
            "SELECT home FROM picks WHERE coupon_id=?", (cid,))}
        assert len(hs) == 1                            # ноги одного матча


def _pcand_bet(db, home, away, bet, padj, price, sport="hockey", day="2026-12-16"):
    import json as j
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,"
               "'pari', ?, ?, '2026-12-15T00:00:00+00:00')",
               (day, day + "T20:00:00Z", sport.upper(), home, away, bet, "team",
                sport, padj, padj, price, padj * price - 1,
                j.dumps({"k": "us", "conf": True})))
    db.commit()


def test_premium_same_game_separate_group(tmp_path):
    """Премиум same-game с joint — отдельная группа (note='premium_sgp'):
    кросс-матч двойник не мешает, счёт премиума общий, банк группы не видит."""
    from footy import vbank
    db = vbank.connect(str(tmp_path / "ps.db"))
    now = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)   # T-40 — в окне
    _pcand_bet(db, "H1", "A1", "П1", 0.88, 1.25)
    _pcand_bet(db, "H2", "A2", "П1", 0.86, 1.28)
    _pcand_bet(db, "H3", "A3", "П1", 0.81, 1.30)
    _pcand_bet(db, "H3", "A3", "ТБ 5.5", 0.80, 1.32)
    vbank._store_joint(db, "2026-12-16", "H3", "A3", "П1", "ТБ 5.5", 0.72)
    assert vbank.premium_decide(db, now) == 2
    notes = sorted(r["note"] for r in db.execute("SELECT note FROM coupons"))
    assert notes == ["premium", "premium_sgp"]
    sgp = db.execute("SELECT stake, price FROM coupons WHERE note='premium_sgp'").fetchone()
    assert sgp["stake"] == 50.0                        # потолок 0.5% премиум-счёта
    assert abs(sgp["price"] - 1.30 * 1.32) < 0.01
    assert len(vbank.premium_state(db)["pending"]) == 2
    assert vbank.state(db)["pending"] == []            # банк премиум-группы не видит
    assert vbank.premium_decide(db, now) == 0          # один матч — одна премиум-ставка


def test_premium_sgp_nba_and_missing_joint_forbidden(tmp_path):
    from footy import vbank
    db = vbank.connect(str(tmp_path / "pn.db"))
    _pcand_bet(db, "H", "A", "П1", 0.85, 1.25, sport="basketball")
    _pcand_bet(db, "H", "A", "ТБ 200.5", 0.82, 1.30, sport="basketball")
    rows = [dict(r) for r in db.execute("SELECT * FROM vbank_cands")]
    assert vbank._premium_sgp(db, rows) == 0           # НБА same-game запрещён
    db.execute("DELETE FROM vbank_cands")
    _pcand_bet(db, "H", "A", "П1", 0.85, 1.25)
    _pcand_bet(db, "H", "A", "ТБ 5.5", 0.82, 1.30)
    rows = [dict(r) for r in db.execute("SELECT * FROM vbank_cands")]
    assert vbank._premium_sgp(db, rows) == 0           # НХЛ без joint — тоже запрещён
    vbank._store_joint(db, "2026-12-16", "H", "A", "П1", "ТБ 5.5", 0.72)
    assert vbank._premium_sgp(db, rows) == 1           # с joint — ставится
    assert db.execute("SELECT note FROM coupons").fetchone()["note"] == "premium_sgp"


def test_record_us_stores_joints(tmp_path, monkeypatch):
    """record_us НХЛ пишет joint пар из матрицы 60 минут с ветвлением ОТ."""
    from types import SimpleNamespace
    monkeypatch.setenv("FOOTY_BANK", "1")
    db = vbank.connect(str(tmp_path / "j.db"))
    g = SimpleNamespace(home="A", away="B", start="2099-10-24T01:00:00Z")
    b1 = SimpleNamespace(label="Победа A (с ОТ)", prob=0.62, best=None, avg=1.8,
                         ru=1.95, ru_book="pari", key=("ml", "home"))
    b2 = SimpleNamespace(label="ТБ 0.5", prob=0.90, best=None, avg=1.1,
                         ru=1.15, ru_book="pari", key=("totals", "over", "0.5"))
    pin = {"pinnacle": {"ml": {"home": 1.8, "away": 2.0},
                        "totals": {"0.5": {"over": 1.1, "under": 7.0}}}}
    m60 = [[0.10, 0.10, 0.05], [0.15, 0.10, 0.10], [0.10, 0.10, 0.10]]
    v = SimpleNamespace(game=g, bets=[b1, b2], per_book=pin,
                        goalies=(SimpleNamespace(name="G1", confirmed=True),
                                 SimpleNamespace(name="G2", confirmed=True)),
                        sgp_matrix=m60, ot_home=0.55)
    vbank.record_us("hockey", v, db)
    r = db.execute("SELECT bet_a, bet_b, joint FROM vbank_joint").fetchone()
    assert r is not None
    # P(победа хозяев с ОТ ∧ ТБ 0.5): все победы хозяев — с голами;
    # не-диагональ i>j: .15+.10+.10; диагональ → ОТ-хозяева: 3·.10·.55
    assert abs(r["joint"] - (0.35 + 0.165)) < 1e-9


def test_football_value_leagues_whitelist(tmp_path, monkeypatch):
    """ТЗ: футбол в контурах — только ЛЧ и топ-5 лиг; остальное отсекается."""
    monkeypatch.setenv("FOOTY_BANK", "1")
    db = vbank.connect(str(tmp_path / "b.db"))
    for comp in ("Кубок России", "Чемпионат Беларуси", "EFL Cup"):
        assert vbank.record_football({"kickoff": "2026-10-24T18:00:00Z",
                                      "competition": comp}, db) == 0
    assert db.execute("SELECT COUNT(*) FROM vbank_cands").fetchone()[0] == 0
    for comp in ("UEFA Champions League", "Premier League", "La Liga",
                 "Bundesliga", "Serie A", "Ligue 1", "Лига Чемпионов"):
        assert any(k in comp.lower() for k in vbank.FOOTBALL_VALUE_LEAGUES)


def test_sand_min_odds_gate(tmp_path):
    """Песочница: кэф < 1.3 не берётся даже при EV ≥ MIN_EV; 1.35 — берётся."""
    db = vbank.connect(str(tmp_path / "b.db"))
    _cand(db, "A", "П1", 1.05 / 1.25, 1.25)   # EV +5%, edge +4 п.п. — но кэф мал
    assert vbank.decide(db, NOW) == 0
    _cand(db, "B", "П1", 1.05 / 1.35, 1.35)   # EV +5%, кэф 1.35 — проходит
    assert vbank.decide(db, NOW) == 1
    cs = db.execute("SELECT price FROM coupons WHERE source='bank'").fetchall()
    assert [c["price"] for c in cs] == [1.35]
