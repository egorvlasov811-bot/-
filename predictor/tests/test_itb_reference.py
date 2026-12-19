"""Справка «Периодные рынки (тотал/ИТБ/фора)»: EV = p*price-1, бейджи
(💎/⚠️/◽) только на модельных линиях, три блока NHL/NBA, обратная
совместимость «цена не установлена». Офлайн: только чтение БД (гард conftest)."""
from datetime import datetime, timedelta, timezone

from footy import basketball_journal as bj, hockey_journal as hj, itb_reference as ir

NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
HOME, AWAY = "New Jersey Devils", "Toronto Maple Leafs"


def _db(tmp_path):
    db = hj.connect(str(tmp_path / "itb.db"))
    start = (NOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, ?, ?, ?)", (NOW.isoformat(), HOME, AWAY, start))
    # основная ИТБ хозяев 2.5: p .646, кэф 1.85 → EV +19.5% → 💎
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '2.5', "
               ".69, NULL, 1.85)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'NJD ИТБ 2.5', 'team', "
               "'home_over', '2.5', 1.85, .69, .646, .195, '')")
    # ИТБ гостей 3: p .72, кэф 1.30 → EV -6.4% → ◽ только вероятная
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'away_over', '3', "
               ".70, NULL, 1.30)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'TOR ИТБ 3', 'team', "
               "'away_over', '3', 1.30, .70, .72, -.064, '')")
    # ИТБ гостей 2.5: p .85, кэф 1.10 → EV -6.5% → ⚠️ переоценка
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'away_over', '2.5', "
               ".84, NULL, 1.10)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'TOR ИТБ 2.5', 'team', "
               "'away_over', '2.5', 1.10, .84, .85, -.065, '')")
    # ИТБ хозяев 3.5 без цены → «цена не установлена»
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '3.5', "
               ".49, NULL, NULL)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'NJD ИТБ 3.5', 'team', "
               "'home_over', '3.5', NULL, .49, .50, NULL, '')")
    # линия без модельного пика → честная линия «(рынок)», без бейджа модели
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '4', "
               ".37, NULL, 2.6)")
    # периодный ИТБ 1-го периода из extra_lines (game_id — хэш, стык по именам)
    db.execute("INSERT INTO extra_lines (id, sport, game_id, taken_at, market, side, "
               "point, fair, ru, ev, home, away, start) VALUES (1, 'hockey', 'hash', "
               "?, 'team_totals_p1', 'team1_over', '0.5', .72, 1.40, .008, ?, ?, ?)",
               (NOW.isoformat(), HOME, AWAY, start))
    db.commit()
    return db


def test_ev_badges_sort_and_period(tmp_path):
    db = _db(tmp_path)
    ms = ir.collect(db, now=NOW)
    assert len(ms) == 1
    m = ms[0]
    assert abs(m["lines"][0]["ev"] - (0.646 * 1.85 - 1)) < 1e-9
    assert [l["badge"] for l in m["lines"]] == ["value", "", "prob", "over", ""]
    assert m["lines"][1]["model"] is False           # рыночная строка без бейджа
    assert m["lines"][-1]["ev"] is None              # без цены EV не считается
    assert len(m["period"]) == 1 and m["period"][0]["period"] == "1"
    assert m["period"][0]["model"] is False          # rolling-оценки нет → рынок
    assert m["period_totals"] == [] and m["period_spreads"] == []
    text = ir.render(ms)
    assert "ИТБ 2.5 · основное время 64.6% · кэф 1.85 · EV +19.5% 💎" in text
    assert "⚠️" in text and "◽" in text
    assert "цена не установлена" in text
    assert (f"ИТБ {HOME} 0.5 (1-й период) (рынок) · 72.0% · кэф 1.40 · EV +0.8%"
            in text)
    assert "ИТБ 4 · основное время (рынок) 37.0% · кэф 2.60" in text
    assert "📊 PDO:" in text and "🥅 Вратари:" in text
    assert "📊 Тотал периода: нет данных" in text
    assert "🎯 ИТБ команд:" in text and "⚖️ Фора периода: нет данных" in text


def test_light_snapshot_falls_back_to_full(tmp_path):
    """Лёгкий/динамический снимок без рынка team → линии из последнего полного."""
    db = _db(tmp_path)
    later = (NOW + timedelta(hours=1)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (2, ?, 7, ?, ?, ?)",
               (later, HOME, AWAY, (NOW + timedelta(hours=5)).isoformat()))
    db.execute("INSERT INTO nhl_lines VALUES (2, 7, 'ml', 'home', '', .7, 1.45, 1.45)")
    db.commit()
    m = ir.collect(db, now=NOW + timedelta(hours=1))[0]
    assert m["taken_at"] == later
    assert m["lines_taken_at"] == NOW.isoformat()    # fallback на снимок 1
    assert len(m["lines"]) == 5
    assert "последний с рынком team" in ir.render([m])


def test_value_only_and_no_price_compat(tmp_path):
    db = _db(tmp_path)
    vo = ir.collect(db, now=NOW, value_only=True)
    assert len(vo) == 1
    assert [l["badge"] for l in vo[0]["lines"]] == ["value"]
    assert vo[0]["period"] == []                     # периодный не валуй — скрыт
    # матч совсем без цен: обратная совместимость
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (2, ?, 8, 'Boston Bruins', 'Chicago Blackhawks', ?)",
               (NOW.isoformat(), (NOW + timedelta(hours=6)).isoformat()))
    db.execute("INSERT INTO nhl_lines VALUES (2, 8, 'team', 'home_over', '2.5', "
               ".6, NULL, NULL)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (2, 8, 'BOS ИТБ 2.5', 'team', "
               "'home_over', '2.5', NULL, .6, .70, NULL, '')")
    db.commit()
    ms = ir.collect(db, now=NOW)
    bos = next(m for m in ms if m["game_id"] == 8)
    assert bos["lines"][0]["price"] is None and bos["lines"][0]["ev"] is None
    assert "цена не установлена" in ir.render([bos])
    assert ir.collect(db, now=NOW, value_only=True)[0]["game_id"] == 7


def test_nba_three_blocks_and_market_lines(tmp_path):
    """NBA: основной ИТБ (side='<команда>_over') + тотал/фора половины из
    extra_lines — рынок Shin, без модельного бейджа; team_totals_h1 нет."""
    db = bj.connect(str(tmp_path / "nba.db"))
    home, away = "Boston Celtics", "Miami Heat"
    start = (NOW + timedelta(hours=6)).isoformat()
    db.execute("INSERT INTO nba_snapshots (id, taken_at, game_id, home, away, start, "
               "m_home, f_home) VALUES (1, ?, 9, ?, ?, ?, .6, .55)",
               (NOW.isoformat(), home, away, start))
    db.execute("INSERT INTO nba_lines VALUES (1, 9, 'team', ?, '110.5', .7, NULL, 1.8)",
               (f"{home}_over",))
    db.execute("INSERT INTO nba_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 9, 'BOS ИТБ 110.5', 'team', ?, "
               "'110.5', 1.8, .7, .72, .296, '')", (f"{home}_over",))
    db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, point, "
               "fair, ru, ev, home, away, start) VALUES "
               "('basketball', 'hashN', ?, 'totals_h1', 'over', '109.5', .55, 1.95, "
               ".0725, ?, ?, ?)", (NOW.isoformat(), home, away, start))
    db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, point, "
               "fair, ru, ev, home, away, start) VALUES "
               "('basketball', 'hashN', ?, 'spreads_h1', 'home', '-3.5', .52, 1.9, "
               "-.012, ?, ?, ?)", (NOW.isoformat(), home, away, start))
    db.commit()
    ms = ir.collect(db, sport="nba", now=NOW)
    assert len(ms) == 1
    m = ms[0]
    assert m["sport"] == "nba"
    assert m["lines"][0]["team"] == home and m["lines"][0]["badge"] == "value"
    assert len(m["period_totals"]) == 1
    tot = m["period_totals"][0]
    assert tot["label"] == "ТБ 109.5 (1-я половина)" and tot["model"] is False
    assert tot["badge"] == "" and abs(tot["ev"] - (0.55 * 1.95 - 1)) < 1e-9
    assert len(m["period_spreads"]) == 1
    assert m["period_spreads"][0]["label"] == f"Фора {home} -3.5 (1-я половина)"
    assert m["period"] == []                    # team_totals_h1 Pinnacle не отдаёт
    text = ir.render(ms)
    assert "🏀" in text and "📊 Тотал периода:" in text and "⚖️ Фора периода:" in text
    assert "ТБ 109.5 (1-я половина) (рынок)" in text
    # all = NHL + NBA; value_only скрывает рыночные строки
    both = ir.collect(db, sport="all", now=NOW)
    assert {m["sport"] for m in both} == {"nba"}     # NHL-снимков в этой базе нет
    vo = ir.collect(db, sport="nba", now=NOW, value_only=True)
    assert vo[0]["period_totals"] == [] and vo[0]["period_spreads"] == []
    assert len(vo[0]["lines"]) == 1


def test_football_first_half_blocks_no_ev(tmp_path):
    """Футбол: снимки из snapshots (kickoff), блоки 1-го тайма из extra_lines;
    RU-цен половин нет → «цена не установлена», EV не считается."""
    db = hj.connect(str(tmp_path / "fb.db"))
    home, away = "Brentford", "Newcastle United"
    start = (NOW + timedelta(hours=20)).isoformat()
    db.execute("INSERT INTO snapshots (id, taken_at, competition, fixture_id, home, "
               "away, kickoff, basis, p_home, p_draw, p_away, m_home, m_draw, m_away, "
               "p_over25, lam_h, lam_a, f_home, f_draw, f_away, f_over25, books) "
               "VALUES (1, ?, 'PL', 77, ?, ?, ?, 'market', .4, .3, .3, .4, .3, .3, "
               ".5, 1.5, 1.2, NULL, NULL, NULL, NULL, 5)",
               (NOW.isoformat(), home, away, start))
    ins = ("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, point, "
           "fair, ru, ev, home, away, start) VALUES ('football', 'hashF', ?, ?, ?, ?, "
           "?, NULL, NULL, ?, ?, ?)")
    db.execute(ins, (NOW.isoformat(), "totals_h1", "over", "1", .55, home, away, start))
    db.execute(ins, (NOW.isoformat(), "team_totals_h1", "team1_over", "0.5", .7,
                     home, away, start))
    db.execute(ins, (NOW.isoformat(), "spreads_h1", "home", "-0.5", .52, home, away, start))
    db.commit()
    ms = ir.collect(db, sport="football", now=NOW)
    assert len(ms) == 1
    m = ms[0]
    assert m["sport"] == "football" and m["lines"] == []
    assert m["period_totals"][0]["label"] == "ТБ 1 (1-й тайм)"
    assert m["period"][0]["label"] == f"ИТБ {home} 0.5 (1-й тайм)"
    assert m["period_spreads"][0]["label"] == f"Фора {home} -0.5 (1-й тайм)"
    assert all(l["ev"] is None and l["price"] is None
               for l in m["period_totals"] + m["period"] + m["period_spreads"])
    text = ir.render(ms)
    assert "⚽" in text and "1-й тайм" in text and "цена не установлена" in text
    assert "1-я половина" not in text


def test_dashboard_and_cli_wiring(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "footy" / "static" / "dashboard.html").read_text(encoding="utf-8")
    assert 'id="itbref"' in html and "/api/itb-reference" in html
    assert ".badge.value" in html and ".badge.over" in html
    assert "Периодные рынки (тотал/ИТБ/фора)" in html
    assert "📊 Тотал периода" in html and "⚖️ Фора периода" in html
    web = (root / "footy" / "web.py").read_text(encoding="utf-8")
    assert 'url.path == "/api/itb-reference"' in web
    cli = (root / "footy" / "cli.py").read_text(encoding="utf-8")
    assert 'sub.add_parser("itb-reference"' in cli
