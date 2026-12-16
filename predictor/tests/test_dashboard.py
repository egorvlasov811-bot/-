from footy import dashboard


def test_collect_returns_all_blocks(tmp_path):
    d = dashboard.collect(str(tmp_path / "empty.db"))
    for key in ("football", "nhl", "nba", "vbank", "picks", "lab", "blocked",
                "roles", "calibration", "clv"):
        assert key in d, key
    assert "d7" in d["clv"] and "d30" in d["clv"]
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


def test_premium_board_three_columns(tmp_path):
    """Эталон: премиум-кандидат (ноги ≥80% по цене не ниже честной), превью
    окон (T-60) и антилист с причинами отказа. Только отображение."""
    import json
    from datetime import datetime, timedelta, timezone
    from footy import dashboard, vbank
    db = vbank.connect(str(tmp_path / "pb.db"))
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def cand(home, away, bet, padj, price, hours, sport="hockey", grp="ml", conf=True):
        ko = (now + timedelta(hours=hours)).isoformat()
        ref = json.dumps({"k": "us", "conf": conf}) if sport == "hockey" else "{}"
        db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
                   "sport, prob, padj, price, book, ev, ref, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (ko[:10], ko, sport.upper(), home, away, bet, grp, sport, padj, padj,
                    price, "pari", padj * price - 1, ref, now.isoformat()))

    cand("H", "A", "Победа H (с ОТ)", 0.85, 1.30, 2)
    cand("H", "A", "H не проиграет (осн. время)", 0.90, 1.15, 2, grp="regdc")
    cand("H", "A", "H ИТБ 2.5 (осн. время)", 0.82, 1.25, 2, grp="team")
    cand("H", "A", "ТБ 5.5 (осн. время)", 0.55, 1.90, 2, grp="regtot")   # модель вне коридора
    cand("H", "A", "Фора H -1.5", 0.85, 1.10, 2, grp="regsp")            # цена ниже порога
    cand("H2", "A2", "Победа H2 (с ОТ)", 0.85, 1.30, 3, conf=False)      # вратари не подтверждены
    cand("Washington Wizards", "Boston Celtics", "Washington Wizards ИТБ 100.5",
         0.85, 1.30, 4, sport="basketball", grp="team")                  # стоп-команда (анти-роль)
    db.commit()

    b = dashboard._premium_board(db)
    c = b["candidate"]
    assert c and c["home"] == "H" and c["leg"]["premium"] is True
    assert c["combo"] and "не проиграет" in c["combo"] and "ИТБ" in c["combo"] and " + " in c["combo"]
    # окно сверки открывается за T-60 до старта
    w0 = b["windows"][0]
    start = datetime.fromisoformat(w0["start"])
    op = datetime.fromisoformat(w0["window_open"])
    assert (start - op).total_seconds() == 60 * 60
    assert any(l["premium"] for l in w0["legs"])
    anti = "\n".join(b["anti"])
    assert "вне коридора 80–90%" in anti
    assert "цена 1.10" in anti and "для spread" in anti
    assert "вратари не подтверждены" in anti
    assert "стоп-команда Washington Wizards" in anti
    # пустая база — блок пуст, не падает
    empty = dashboard._premium_board(vbank.connect(str(tmp_path / "e.db")))
    assert empty == {"candidate": None, "windows": [], "anti": [], "sgp": []}
    # отдельная группа same-game с joint: пара премиум-ног матча H–A
    day2 = (now + timedelta(hours=2)).date().isoformat()
    vbank._store_joint(db, day2, "H", "A", "Победа H (с ОТ)",
                       "H не проиграет (осн. время)", 0.78)
    db.commit()
    b2 = dashboard._premium_board(db)
    assert b2["sgp"] and b2["sgp"][0]["home"] == "H"
    s = b2["sgp"][0]
    assert abs(s["joint"] - 0.78) < 1e-9 and abs(s["odds"] - 1.15 * 1.30) < 0.01
    assert abs(s["ev"] - (0.78 * 1.495 - 1)) < 1e-6
    assert b2["windows"][0]["sgp"] is not None
    d = dashboard.collect(str(tmp_path / "pb.db"))
    assert "premium_board" in d and d["premium_board"]["candidate"]


def test_refresh_line_forces_live_and_returns_timestamp(monkeypatch):
    """Ручной клик обходит 30-минутный кэш линии (FOOTY_ODDS_CACHE_TTL=0)
    и возвращает refreshed_at для таймстампа на клиенте."""
    import subprocess
    from footy import web
    seen = []

    class P:
        returncode = 0
        stdout = "Снимков записано: 3"
        stderr = ""

    def fake_run(cmd, **kw):
        seen.append((cmd, kw.get("env")))
        return P()

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = web._refresh_line()
    assert out["ok"] and out["refreshed_at"]
    assert len(seen) == 2
    for cmd, env in seen:
        assert "--snapshot" in cmd
        assert env["FOOTY_ODDS_CACHE_TTL"] == "0"


def test_selections_shadows_and_reasons(tmp_path):
    """Отобранные котировки: основной выбор — самый вероятный исход,
    тень — value (лучший EV) и риск; у каждого вердикта есть причина."""
    from datetime import datetime, timedelta, timezone
    from footy import picks, dashboard
    db = picks.connect(str(tmp_path / "t.db"))
    db.executescript("""
    CREATE TABLE nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL, m_over55 REAL,
      g_home TEXT, g_away TEXT, g_confirmed INTEGER);
    CREATE TABLE nhl_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT,
      point TEXT, fair REAL, best REAL, ru REAL);
    """)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    taken = (now - timedelta(minutes=30)).isoformat()
    start = (now + timedelta(hours=12)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots VALUES (1, ?, 7, 'H', 'A',"
               " ?, NULL, NULL, NULL, NULL, NULL, NULL)", (taken, start))
    # сыгравший матч со старым снимком — в отбор не попадает (регрессия: дашборд
    # показывал котировки трёхдневной давности)
    past = (now - timedelta(days=3)).isoformat().replace("+00:00", "Z")
    db.execute("INSERT INTO nhl_snapshots VALUES (2, ?, 8, 'Old', 'Old B',"
               " ?, NULL, NULL, NULL, NULL, NULL, NULL)", (taken, past))
    db.execute("INSERT INTO nhl_lines VALUES (2, 8, 'ml', 'home', '', .62, 1.6, 1.60)")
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
