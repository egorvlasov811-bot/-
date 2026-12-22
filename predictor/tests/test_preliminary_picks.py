"""Предварительные ставки: ноги модели ≥68% из снимков + факторы из БД.
Только локальная БД — 0 запросов к API (офлайн-гард conftest)."""
from datetime import datetime, timedelta, timezone

from footy import cli, preliminary_picks as pp

# 15:00 МСК — до фикс-снимка 21:00; не зависим от реальных часов прогона
NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)


def _db(tmp_path):
    from footy import basketball_journal as bj, hockey_factors as hf, hockey_journal as hj
    path = str(tmp_path / "p.db")
    db = hj.connect(path)
    bj.connect(path).close()
    hf.connect(db)
    return db, path


def _seed(db, now=None):
    now = now or NOW
    start = (now + timedelta(hours=5)).isoformat()
    soon = (now + timedelta(hours=1.5)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start, "
               "g_home, g_away, g_confirmed) VALUES (1, ?, 7, 'Колорадо', 'Айлендерс', "
               "?, 'Георгиев', 'Сорокин', 1)", (now.isoformat(), start))
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (2, ?, 8, 'Вегас', 'Даллас', ?)", (now.isoformat(), soon))
    # вчерашний матч Колорадо → B2B
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (90, ?, 90, 'Колорадо', 'Юта', ?)",
               ((now - timedelta(days=1)).isoformat(),
                (now - timedelta(days=1)).isoformat()))
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .70, 1.5, 1.5)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'Победа Колорадо с ОТ', 'ml', "
               "'home', '', 1.5, .70, .72, .08, '')")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'ТБ 5.5', 'totals', 'over', '5.5', "
               "1.9, .55, .60, .05, '')")          # ниже порога 68%
    db.execute("INSERT INTO nhl_lines VALUES (2, 8, 'ml', 'home', '', .74, 1.42, 1.42)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (2, 8, 'Победа Вегас с ОТ', 'ml', 'home', "
               "'', 1.42, .74, .75, .065, '')")
    db.execute("INSERT INTO nba_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 1, 'Бостон', 'Майами', ?)", (now.isoformat(), start))
    # цена Пари в lines.ru: journal-ноги считают EV строго по ней (18.12)
    db.execute("INSERT INTO nba_lines (snapshot_id, game_id, market, side, point, "
               "fair, best, ru) VALUES (1, 1, 'ml', 'home', '', .70, 1.6, 1.6)")
    db.execute("INSERT INTO nba_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 1, 'Победа Бостон', 'ml', 'home', '', "
               "1.6, .70, .70, .12, '')")
    db.commit()


def test_collect_min_prob_and_features(tmp_path):
    from footy import hockey_factors as hf
    db, path = _db(tmp_path)
    _seed(db)
    hf.add_injury(db, "Колорадо", "Маккиннон", status="out", star=True)
    picks = pp.collect_picks(db, now=NOW)
    assert len(picks) == 3                       # .72 NHL, .75 NHL, .70 NBA; .60 отсечён
    assert all(p["prob"] >= 0.68 for p in picks)
    assert picks[0]["ev"] >= picks[-1]["ev"]     # сортировка по EV убыв.
    col = next(p for p in picks if p["home"] == "Колорадо")
    f = col["features"]
    assert f["injuries"]["home"][0]["player"] == "Маккиннон"
    assert f["injuries"]["home"][0]["star"]
    assert f["goalies"]["home"]["name"] == "Георгиев"
    assert f["goalies"]["home"]["confirmed"]
    assert f["b2b"]["home"] and not f["b2b"]["away"]
    assert f["pdo"] is None and f["shots"] is None      # нет данных — честно
    assert abs(col["prob_adj"] - 0.72) < 1e-9           # <80% — де-байас не применяется
    assert col["after_fixed"] is False                  # снимок до 21:00 МСК
    text = pp.render(picks)
    assert "Предварительные ставки" in text and "Маккиннон" in text
    assert "нет данных" in text
    assert pp.render(picks, min_ev=0.10) .count("Вероятность") == 1   # фильтр EV бота


def test_hours_before_and_cli(tmp_path, capsys):
    db, path = _db(tmp_path)
    # CLI читает реальные часы — сеем и читаем от них, без зависимости от времени прогона
    real = datetime.now(timezone.utc)
    _seed(db, now=real)
    soon = pp.collect_picks(db, hours_before=2, now=real)
    assert len(soon) == 1 and soon[0]["home"] == "Вегас"
    rc = cli.main(["preliminary", "--db", path, "--sport", "nhl"])
    out = capsys.readouterr().out
    assert rc == 0 and "Колорадо" in out and "Бостон" not in out
    rc = cli.main(["preliminary", "--db", path, "--hours-before", "2"])
    out = capsys.readouterr().out
    assert rc == 0 and "Вегас" in out and "Колорадо" not in out


def test_notify_modes_and_dedup(tmp_path):
    db, path = _db(tmp_path)
    _seed(db)
    sent = []
    fake = lambda c, t: sent.append(t)
    fixed_now = NOW.replace(hour=18, minute=0, second=0, microsecond=0)  # 21:00 МСК
    n = pp.notify(path, now=fixed_now, send=fake, recipients=[42])
    assert n == 1 and "Предварительные ставки" in sent[0]
    assert pp.notify(path, now=fixed_now, send=fake, recipients=[42]) == 0
    # prematch: за 1.5 ч до старта Вегас (матч через 1–2 ч)
    pre_now = NOW + timedelta(hours=0.5)
    n = pp.notify(path, now=pre_now, send=fake, recipients=[42])
    assert n == 1
    # вне режимов — не шлёт
    assert pp.notify(path, now=NOW, send=fake, recipients=[42]) == 0


def test_is_value_split_and_value_only(tmp_path):
    db, path = _db(tmp_path)
    start = (NOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, 'H', 'A', ?)", (NOW.isoformat(), start))
    # p=0.72: кэф 1.3792 → EV≈−0.007 (не валуй); кэф 1.53 → EV≈+0.10 (валуй,
    # порог отбора +5% с 18.12)
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .70, 1.3792, 1.3792)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'Победа H', 'ml', 'home', '', "
               "1.3792, .70, .72, -.007, '')")
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'totals', 'over', '5.5', .70, 1.53, 1.53)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'ТБ 5.5', 'totals', 'over', '5.5', "
               "1.53, .70, .72, .10, '')")
    db.commit()
    picks = pp.collect_picks(db, now=NOW)
    by = {p["label"]: p for p in picks}
    assert by["Победа H"]["is_value"] is False
    assert abs(by["Победа H"]["ev"] - (-0.007)) < 1e-3
    assert by["ТБ 5.5"]["is_value"] is True
    assert abs(by["ТБ 5.5"]["ev"] - 0.1016) < 1e-3
    vo = pp.collect_picks(db, now=NOW, value_only=True)
    assert [p["label"] for p in vo] == ["ТБ 5.5"]
    # де-байас не трогает 72% (порог верхнего бакета 80%)
    assert by["Победа H"]["prob_adj"] == 0.72
    text = pp.render(picks, min_ev=pp.BOT_MIN_EV)
    assert "ставим только валуи" in text and "Победа H" not in text
    assert "💎 валуй" in pp.render(picks)


def test_threshold_5pct_and_overconfidence(tmp_path):
    """Порог отбора +8% (18.12 вечер, было +5%): EV+3% и EV+5.9% не попадают;
    EV+8% при модели 72% попадает; модель 78% при рынке 68% (EV+14.7%) —
    overconfidence, не валуй. Числа согласованы: implied = 1/кэф, EV = p·кэф − 1
    (пример ТЗ «+6% при рынке 74%» арифметически невозможен: EV = 0.72/0.74 − 1 < 0)."""
    db, path = _db(tmp_path)
    start = (NOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, 'H', 'A', ?)", (NOW.isoformat(), start))
    cases = [("ml", "home", "", .70, 1.4714, "EV3"),        # +3.0%
             ("totals", "over", "5.5", .72, 1.4706, "EV6"),  # +5.9% — между порогами
             ("totals", "over", "6.5", .72, 1.50, "EV8"),    # +8.0%, implied 67%
             ("spreads", "home", "-1.5", .78, 1.4706, "OC")]  # +14.7%, модель 78%
    for i, (mk, side, pt, model, price, tag) in enumerate(cases):
        db.execute("INSERT INTO nhl_lines VALUES (1, 7, ?, ?, ?, .70, ?, ?)",
                   (mk, side, pt, price, price))
        db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, ?, ?, ?, ?, ?, ?, ?, ?, '')",
                   (tag, mk, side, pt, price, model, model, model * price - 1))
    db.execute("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, point, "
               "fair, ru, ev, home, away, start) VALUES ('basketball', 'hX', ?, "
               "'totals_h1', 'over', '109.5', .78, 1.4706, .147, 'H', 'A', ?)",
               (NOW.isoformat(), start))
    db.execute("INSERT INTO nba_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 9, 'H', 'A', ?)", (NOW.isoformat(), start))
    db.commit()
    full = pp.collect_picks(db, now=NOW)
    by = {p["label"]: p for p in full}
    assert by["EV3"]["is_value"] is False                  # ниже порога +8%
    assert by["EV6"]["is_value"] is False                  # +5.9% < +8% (было валуем)
    assert by["EV8"]["is_value"] is True                   # 72% ≤ 75% — не overconf
    assert by["OC"]["is_value"] is False                   # 78% > 75%, рынок 68%
    mkt = next(p for p in full if p["source"] == "market")
    assert mkt["is_value"] is False                        # рыночная нога тоже под фильтром
    vo = pp.collect_picks(db, now=NOW, value_only=True)
    assert [p["label"] for p in vo] == ["EV8"]
    text = pp.render(full, min_ev=pp.BOT_MIN_EV)
    assert "EV8" in text and "OC" not in text and "EV3" not in text
    assert "EV6" not in text
    assert "overconfidence" in pp.render(full)


def test_pdo_overheat_flag_display_only(tmp_path):
    """PDO last10 >1.05 или <0.95 → флаг перегретости (бейдж/строка бота);
    NULL → False; EV/вероятности не меняются."""
    from footy import team_form
    db, path = _db(tmp_path)
    db.executescript(team_form.SCHEMA)
    _seed(db)
    cold = pp.collect_picks(db, now=NOW)
    col = next(p for p in cold if p["home"] == "Колорадо")
    assert col["pdo_overheated"] == {"home": False, "away": False}
    db.execute("INSERT INTO nhl_team_form (team, taken_at, last10_pdo, goalie_status) "
               "VALUES ('Колорадо', ?, 1.08, 'confirmed')", (NOW.isoformat(),))
    db.commit()
    hot = pp.collect_picks(db, now=NOW)
    h = next(p for p in hot if p["home"] == "Колорадо")
    assert h["pdo_overheated"]["home"] is True
    assert (h["ev"], h["prob"], h["prob_adj"]) == (col["ev"], col["prob"], col["prob_adj"])
    assert "⚠️ PDO перегрет у Колорадо: last10=1.080" in pp.render(hot)
    for val, expect in ((1.00, False), (None, False), (0.94, True)):
        db.execute("UPDATE nhl_team_form SET last10_pdo=? WHERE team='Колорадо'", (val,))
        db.commit()
        p = next(p for p in pp.collect_picks(db, now=NOW) if p["home"] == "Колорадо")
        assert p["pdo_overheated"]["home"] is expect
        assert p["ev"] == col["ev"]
    html = open(pp.__file__.replace("preliminary_picks.py", "static/dashboard.html"),
                encoding="utf-8").read()
    assert "pdo_overheated" in html and "PDO перегрет" in html and ".badge.warn" in html


def test_pdo_badge_is_display_only(tmp_path):
    """Инвариант: перегретая (1.09) и нормальная (1.00) PDO-нога идентичны по
    ev/prob/prob_adj/is_value; отличается только флаг pdo_overheated."""
    from footy import team_form
    db, path = _db(tmp_path)
    db.executescript(team_form.SCHEMA)
    _seed(db)
    fields = ("ev", "prob", "prob_adj", "is_value")

    def snapshot(val):
        db.execute("DELETE FROM nhl_team_form")
        if val is not None:
            db.execute("INSERT INTO nhl_team_form (team, taken_at, last10_pdo) "
                       "VALUES ('Колорадо', ?, ?)", (NOW.isoformat(), val))
        db.commit()
        p = next(p for p in pp.collect_picks(db, now=NOW) if p["home"] == "Колорадо")
        return {k: p[k] for k in fields}, p["pdo_overheated"]["home"]

    hot, hot_flag = snapshot(1.09)
    norm, norm_flag = snapshot(1.00)
    assert hot == norm                      # расчёт не двигается от PDO
    assert hot_flag is True and norm_flag is False


def test_pdo_overheated_never_filters(tmp_path):
    """Нога с EV ≥ BOT_MIN_EV и перегретой PDO остаётся валуем и в списке
    value_only: бейдж не отсекает (отсев по PDO запрещён)."""
    from footy import team_form
    db, path = _db(tmp_path)
    db.executescript(team_form.SCHEMA)
    _seed(db)
    db.execute("INSERT INTO nhl_team_form (team, taken_at, last10_pdo, goalie_status) "
               "VALUES ('Колорадо', ?, 1.09, 'confirmed')", (NOW.isoformat(),))
    db.commit()
    vo = pp.collect_picks(db, now=NOW, value_only=True)
    col = next(p for p in vo if p["home"] == "Колорадо")
    assert col["pdo_overheated"]["home"] is True
    assert col["is_value"] is True and col["ev"] >= pp.BOT_MIN_EV


def test_dashboard_section_and_endpoint_wiring(tmp_path):
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert 'id="prelim"' in html and "Предварительные ставки" in html
    assert "/api/preliminary" in html and "setInterval" in html
    assert "prelimValueOnly = true" in html and "только валуи" in html
    assert "💎 валуй EV" in html and "только вероятная" in html
    src = open(web.__file__, encoding="utf-8").read()
    assert "/api/preliminary" in src


def test_period_legs_join_by_names_not_hash(tmp_path, monkeypatch):
    """extra_lines.game_id — хэш события Odds API: периодные ноги должны
    находиться по именам команд (регрессия на пустой join по числовому id)."""
    from footy import rolling_form
    db, path = _db(tmp_path)
    _seed(db)
    monkeypatch.setattr(rolling_form, "leg_estimate",
                        lambda db, leg, h, a: {"adj": 0.75})
    start = (NOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO extra_lines (id, sport, game_id, taken_at, market, side, "
               "point, fair, ru, ev, home, away, start) VALUES (1, 'hockey', "
               "'3c423eb32849c807946625f1a425c92f', ?, 'team_totals_p1', "
               "'team1_over', '0.5', .70, 1.5, .05, 'Колорадо', 'Айлендерс', ?)",
               (NOW.isoformat(), start))
    db.commit()
    picks = pp.collect_picks(db, now=NOW)
    roll = [p for p in picks if p["source"] == "rolling"]
    assert len(roll) == 1
    assert roll[0]["prob"] == 0.75 and "в 1-м периоде" in roll[0]["label"]
    assert roll[0]["home"] == "Колорадо"
    # строка новее снимка не подмешивается
    db.execute("UPDATE extra_lines SET taken_at=?",
               ((NOW + timedelta(hours=1)).isoformat(),))
    db.commit()
    assert [p for p in pp.collect_picks(db, now=NOW)
            if p["source"] == "rolling"] == []


def test_nba_period_market_legs(tmp_path):
    """NBA периодные ноги из extra_lines: p = Shin (рынок), без де-байаса;
    только p ≥ 68% И EV ≥ +1%; source='market', пометка «(рынок)»."""
    db, path = _db(tmp_path)
    _seed(db)
    start = (NOW + timedelta(hours=5)).isoformat()
    ins = ("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, point, "
           "fair, ru, ev, home, away, start) VALUES ('basketball', 'hN', ?, ?, ?, ?, "
           "?, ?, ?, 'Бостон', 'Майами', ?)")
    db.execute(ins, (NOW.isoformat(), "totals_h1", "over", "109.5", .72, 1.5, .08, start))
    db.execute(ins, (NOW.isoformat(), "spreads_h1", "home", "-3.5", .60, 1.9, .14, start))
    db.execute(ins, (NOW.isoformat(), "totals_h1", "under", "109.5", .75, 1.30, -.025, start))
    db.commit()
    picks = pp.collect_picks(db, sport="nba", now=NOW)
    mkt = [p for p in picks if p["source"] == "market"]
    assert len(mkt) == 1                     # p<68% и EV<+1% отсечены
    leg = mkt[0]
    assert leg["market"] == "totals_h1" and leg["label"].endswith("(рынок)")
    assert leg["prob"] == leg["prob_adj"] == 0.72      # де-байас не применяется
    assert abs(leg["ev"] - (0.72 * 1.5 - 1)) < 1e-9 and leg["is_value"]
    assert "рынок Shin, без де-байаса" in pp.render(picks)
    # бот/дашборд без спорт-фильтра видят оба вида
    allp = pp.collect_picks(db, now=NOW)
    assert {p["sport"] for p in allp} == {"nhl", "nba"}


def test_football_period_legs_need_ru_price(tmp_path):
    """Футбол: нога 1-го тайма появляется только с RU-ценой и EV≥+1%;
    без цены (реальность Пари/Фонбет) — ног нет, справка живёт в itb-reference."""
    db, path = _db(tmp_path)
    _seed(db)
    start = (NOW + timedelta(hours=20)).isoformat()
    db.execute("INSERT INTO snapshots (id, taken_at, competition, fixture_id, home, "
               "away, kickoff, basis, p_home, p_draw, p_away, m_home, m_draw, m_away, "
               "p_over25, lam_h, lam_a, f_home, f_draw, f_away, f_over25, books) "
               "VALUES (1, ?, 'PL', 77, 'Brentford', 'Newcastle United', ?, 'market', "
               ".4, .3, .3, .4, .3, .3, .5, 1.5, 1.2, NULL, NULL, NULL, NULL, 5)",
               (NOW.isoformat(), start))
    ins = ("INSERT INTO extra_lines (sport, game_id, taken_at, market, side, point, "
           "fair, ru, ev, home, away, start) VALUES ('football', 'hF', ?, ?, ?, ?, "
           "?, ?, ?, 'Brentford', 'Newcastle United', ?)")
    db.execute(ins, (NOW.isoformat(), "totals_h1", "over", "1", .72, None, None, start))
    db.commit()
    assert [p for p in pp.collect_picks(db, sport="football", now=NOW)
            if p["source"] == "market"] == []          # RU-цены нет → ног нет
    db.execute("UPDATE extra_lines SET ru=1.5, ev=.08 WHERE market='totals_h1'")
    db.commit()
    legs = [p for p in pp.collect_picks(db, sport="football", now=NOW)
            if p["source"] == "market"]
    assert len(legs) == 1
    leg = legs[0]
    assert leg["sport"] == "football" and leg["label"].endswith("(1-й тайм) (рынок)")
    assert leg["prob"] == leg["prob_adj"] == 0.72 and leg["is_value"]
    assert "⚽" in pp.render(legs)
