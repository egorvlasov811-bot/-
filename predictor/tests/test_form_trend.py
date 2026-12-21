"""form_trend «сезон/L10/L5» одной строкой для периодных ног (спека 21.12):
payload preliminary + morning_report + dashboard; основные рынки не трогаются.
Формат: все три части при наличии сезона; без сезона — L10 → L5; совсем нет
данных — «—/—/—»."""
from datetime import datetime, timedelta, timezone

from footy import advice_journal as aj, hockey_journal as hj
from footy import preliminary_picks as pp, real_bets as rb, settle_loop
from footy import team_form as tf

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"


def test_form_trend_formats():
    assert pp._form_trend(None, 0.7, 1.0) == "70.0% → 100.0%"
    assert pp._form_trend(None, None, None) == "—/—/—"
    assert pp._form_trend(0.727, 0.7, 1.0) == "72.7% → 70.0% → 100.0%"
    assert pp._form_trend(0.5, None, None) == "50.0%"


def test_main_markets_untouched(tmp_path):
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    legs = pp.collect_picks(db, now=PNOW)
    assert legs and all(p["form_trend"] is None for p in legs
                        if not p["is_period_market"])
    text = pp.render(legs)
    assert "сезон/L10/L5" not in text
    # синтетическая периодная нога: сегмент появляется в строке ноги
    p = dict(legs[0])
    p["is_period_market"] = True
    p["form_trend"] = "70.0% → 100.0%"
    assert "сезон/L10/L5: 70.0% → 100.0%" in pp.render([p])
    db.close()


def _morning_db(tmp_path):
    db = aj.connect(str(tmp_path / "ft.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(tf.SCHEMA)
    db.executescript(rb.SCHEMA)
    for home, away, prob in (("H Form", "A Form", 0.86),
                             ("H No", "A No", 0.80), ("H Main", "A Main", 0.75)):
        db.execute("INSERT INTO betting_journal (ts, event_date, kind, source, sport, "
                   "home, away, bet, prob, price, stake, status, result) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (NOW.isoformat(), DAY + "T20:00:00+00:00", "tip", "us", "nhl",
                    home, away,
                    "П2 (2-й период) Команда не проиграет" if home != "H Main"
                    else "П1", prob, 1.38, 0.01, "ok", 0))
    db.execute("INSERT INTO nhl_team_form (team, taken_at, win_rate_l10, win_rate_l5) "
               "VALUES (?,?,?,?)",
               ("H Form", (NOW - timedelta(hours=1)).isoformat(), 0.7, 1.0))
    bid = rb.add_bet(db, date=DAY, sport="nhl", match="H Form vs A Form",
                     market="team_totals_p2", side="team1_over", point="0.5",
                     stake_pct=0.005, odds=1.38, fair_prob=0.7)
    rb.settle_bet(db, bid, "lost", now=NOW)
    db.commit()
    return db


def test_morning_report_period_trend_and_dashes(tmp_path):
    db = _morning_db(tmp_path)
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert "сезон/L10/L5: 70.0% → 100.0%" in text
    assert "—/—/—" in text                      # нога без данных формы
    main = next(t for t in rep["top_missed"] if t["home"] == "H Main")
    assert main["form_trend"] is None           # основной рынок не тронут
    real = rep["real"][0]
    assert real["form_trend"] == "70.0% → 100.0%"
    # сезонная часть появляется, когда есть сыгранные матчи команды
    for i in range(2):
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (NOW.isoformat(), i, "H Form", f"Opp{i}",
                    f"2026-12-{10 + i}T20:00:00Z"))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (i, 3, 1, "REG"))
    db.commit()
    text2 = settle_loop.render_report(settle_loop.morning_report(db, date=DAY, now=NOW))
    assert "сезон/L10/L5: 100.0% → 70.0% → 100.0%" in text2
    db.close()


def test_season_win_rates_dedup(tmp_path):
    db = aj.connect(str(tmp_path / "sw.db"))
    db.executescript(hj.SCHEMA)
    for snap in (1, 2):   # два снимка одного матча — не удваивают сезон
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (NOW.isoformat(), snap, "H", "A", "2026-12-10T20:00:00Z"))
    db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
               "VALUES (?,?,?,?)", (1, 3, 1, "REG"))
    db.commit()
    assert tf.season_win_rates(db)["H"] == 1.0
    assert tf.season_win_rates(db)["A"] == 0.0
    db.close()
