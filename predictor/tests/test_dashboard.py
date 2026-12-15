from footy import dashboard


def test_collect_returns_all_blocks(tmp_path):
    d = dashboard.collect(str(tmp_path / "empty.db"))
    for key in ("football", "nhl", "nba", "vbank", "picks", "lab", "blocked",
                "roles", "calibration"):
        assert key in d, key
    assert d["vbank"]["bank"] == d["vbank"]["start"] == 10000.0
    assert d["vbank"]["target"] == 100000.0
    assert d["vbank"]["progress"] == 0.1
    # пустые журналы — без ошибок, просто нули
    assert d["nba"]["matches"] == 0 and d["nhl"]["matches"] == 0
    # роли читаются из конфига даже без базы
    assert d["roles"]["golden"] and d["roles"]["anti"]
    nba_golden = [r for r in d["roles"]["golden"] if r["sport"] == "nba"]
    assert any(r["n"] and r["n"] >= 50 for r in nba_golden)


def test_collect_real_db_shape():
    d = dashboard.collect()
    assert set(("football", "nhl", "nba", "vbank", "picks")) <= set(d)
    assert isinstance(d["picks"], dict)


def test_markets_vb_and_open_bets(tmp_path):
    """Все время по рынкам по вирт. билетам: одинар, возврат, экспресс; открытые."""
    from footy import picks, dashboard
    db = picks.connect(str(tmp_path / "t.db"))

    def coupon(source, kind, stake):
        cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                         "VALUES ('2026-12-01T00:00:00+00:00', ?, ?, 1.9, ?)",
                         (source, stake, kind))
        return cur.lastrowid

    def leg(cid, source, bet, grp, price, prob, result, stake=None):
        db.execute("INSERT INTO picks (created_at, source, coupon_id, sport, home, away, "
                   "kickoff, bet, grp, prob, price, stake, result) VALUES "
                   "('2026-12-01T00:00:00+00:00', ?, ?, 'hockey', 'H', 'A', "
                   "'2026-12-02T00:00:00Z', ?, ?, ?, ?, ?, ?)",
                   (source, cid, bet, grp, prob, price, stake, result))

    c1 = coupon("sandbox", "111", 100)          # одинар выиграл
    leg(c1, "sandbox", "Фора гостей +1.5", "spread", 1.5, 0.7, 1, stake=100)
    c2 = coupon("sandbox", "111", 100)          # одинар возврат
    leg(c2, "sandbox", "ТБ 5.5", "totals", 1.9, 0.55, 0.5, stake=100)
    c3 = coupon("sandbox", "111", 100)          # экспресс: одна нога проиграла
    leg(c3, "sandbox", "Победа H (с ОТ)", "ml", 2.0, 0.5, 1)
    leg(c3, "sandbox", "ТБ 6.5", "totals", 1.8, 0.5, 0)
    c4 = coupon("bank", "single", 200)          # открытая ставка банка
    leg(c4, "bank", "ИТМ 3 (осн. время)", "team", 1.6, 0.62, None, stake=200)
    db.commit()

    mv = dashboard._markets_vb(db)
    rows = {r["grp"]: r for r in mv["rows"]}
    assert mv["closed"] == 4                    # 4 ноги рассчитано
    assert rows["spread"]["w"] == 1 and rows["spread"]["pnl"] == 50
    assert rows["totals"]["p"] == 1 and rows["totals"]["ann"] == 0
    assert "ml" not in rows                       # ноги экспресса — только в строке «экспресс»
    exp = rows["экспресс"]
    assert exp["l"] == 1 and exp["pnl"] == -100 and exp["hit"] == 0.0
    ob = dashboard.open_bets(db)
    assert len(ob) == 1 and ob[0]["source"] == "bank" and ob[0]["price"] == 1.6
    d = dashboard.collect(str(tmp_path / "t.db"))
    assert "markets_vb" in d and "open_bets" in d


def test_selections_shadows_and_reasons(tmp_path):
    """Отобранные котировки: основной выбор — самый вероятный исход,
    тень — value (лучший EV) и риск; у каждого вердикта есть причина."""
    from footy import picks, dashboard
    db = picks.connect(str(tmp_path / "t.db"))
    db.executescript("""
    CREATE TABLE nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL, m_over55 REAL,
      g_home TEXT, g_away TEXT, g_confirmed INTEGER);
    CREATE TABLE nhl_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT,
      point TEXT, fair REAL, best REAL, ru REAL);
    """)
    db.execute("INSERT INTO nhl_snapshots VALUES (1, '2026-12-15T10:00:00+00:00', 7, 'H', 'A',"
               " '2026-12-16T02:00:00Z', NULL, NULL, NULL, NULL, NULL, NULL)")
    # ml: фаворит дома (fair .62) — для блока «фаворит»
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .62, 1.6, 1.60)")
    # value: шанс .44, кэф 2.30 (EV +1.2%)
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'totals', 'over', '5.5', .44, 2.3, 2.30)")
    # самый вероятный: шанс .70, кэф занижен (EV минус) — вердикт «не ставь» с причиной
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '3.5', .70, 1.45, 1.40)")
    # рисковая — слабее по EV, чем value-нога
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'spreads', 'away', '+1.5', .50, 1.95, 1.95)")
    # «железная» нога вне рабочей зоны (кэф 1.12): не должна стать основным выбором
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'regdc', 'X2', '', .85, 1.12, 1.12)")
    db.commit()
    out = dashboard._selections(db)
    assert len(out) == 1
    g = out[0]
    assert g["fav"] == "H" and g["fav_price"] == 1.6
    # основной выбор — максимальный шанс, даже если цена в минус
    assert g["main"]["prob"] == 0.70
    assert g["main"]["verdict"] == "не ставь"
    assert "порога" in g["main"]["why"]
    kinds = [s["kind"] for s in g["shadows"]]
    assert kinds == ["value", "risk"], kinds
    value = g["shadows"][0]
    assert value["verdict"] == "можно" and "перевес" in value["why"]
    d = dashboard.collect(str(tmp_path / "t.db"))
    assert "selections" in d
