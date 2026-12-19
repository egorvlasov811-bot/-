"""Признак home/away у ИТБ (18.12): парсинг, payload, shadow-бейдж away_over
(предупреждение, не фильтр), разрез team_total_bets для пересмотра."""
from datetime import datetime, timedelta, timezone

from footy import dashboard, preliminary_picks as pp, settle_loop

NOW = datetime(2026, 12, 16, 19, 20, tzinfo=timezone.utc)


def test_parse_home_away_cases():
    f = pp.parse_home_away
    assert f("Seattle Kraken ИТБ 2", "Columbus Blue Jackets", "Seattle Kraken") == (True, "away")
    assert f("ИТБ Seattle Kraken 2", "Columbus Blue Jackets", "Seattle Kraken") == (True, "away")
    assert f("Фора Dallas Stars +1.5", "Dallas Stars", "Boston Bruins") == (False, "match")
    assert f("ТБ 5.5", "Dallas Stars", "Boston Bruins") == (False, "match")
    assert f("Dallas Stars ИТБ 2.5", "Dallas Stars", "Boston Bruins") == (True, "home")
    assert f("Boston Bruins ИТМ 3.5", "Dallas Stars", "Boston Bruins") == (True, "away")
    assert f("ИТБ1 (0.5)", "Химки", "Спартак") == (True, "home")
    assert f("ИТБ2 (0.5)", "Химки", "Спартак") == (True, "away")
    assert f("ИТБ 2.5", "Химки", "Спартак") == (True, "match")


def test_payload_fields_and_away_not_filtered(tmp_path):
    """away_over ИТБ остаётся валуем (EV/prob не меняются), бейдж — в render."""
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'away_over', '2.5', "
               ".75, 1.5, 1.5)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'Айлендерс ИТБ 2.5', 'team', "
               "'away_over', '2.5', 1.5, .75, .75, .125, '')")
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '3', "
               ".75, 1.5, 1.5)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'Колорадо ИТБ 3', 'team', "
               "'home_over', '3', 1.5, .75, .75, .125, '')")
    db.commit()
    legs = pp.collect_picks(db, now=PNOW)
    away = next(p for p in legs if p["label"] == "Айлендерс ИТБ 2.5")
    home = next(p for p in legs if p["label"] == "Колорадо ИТБ 3")
    assert away["is_team_total"] is True and away["team_side"] == "away"
    assert home["is_team_total"] is True and home["team_side"] == "home"
    ml = next(p for p in legs if p["market"] == "ml" and p["home"] == "Колорадо")
    assert ml["is_team_total"] is False and ml["team_side"] == "match"
    # регрессия: EV/prob/is_value не тронуты признаком
    assert abs(away["ev"] - (away["prob_adj"] * away["price"] - 1)) < 1e-9
    assert away["is_value"] is True          # away_over НЕ отсеивается
    text = pp.render(legs)
    assert "🏠 гостевая ИТБ (недокалибровано)" in text
    assert text.count("🏠 гостевая ИТБ (недокалибровано)") == 1   # только away


def test_premium_board_payload_and_html_badge(tmp_path):
    import json
    from footy import vbank, web
    db = vbank.connect(str(tmp_path / "p.db"))
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'ru')",
               (ko[:10], ko, "NHL", "H", "A", "A ИТБ 2.5 (осн. время)", "team",
                "hockey", 0.8, 0.8, 1.3, "pari", 0.04,
                json.dumps({"k": "us", "conf": True}), NOW.isoformat()))
    db.commit()
    b = dashboard._premium_board(db)
    leg = b["windows"][0]["legs"][0]
    assert leg["is_team_total"] is True and leg["team_side"] == "away"
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert "🏠 гостевая ИТБ (недокалибровано)" in html
    assert 'p.is_team_total && p.team_side === "away"' in html
    assert 'l.is_team_total && l.team_side === "away"' in html


def test_settle_records_home_away_split(tmp_path):
    from footy import advice_journal as aj, picks, real_bets as rb
    db = aj.connect(str(tmp_path / "s.db"))
    db.executescript(rb.SCHEMA)
    pid = picks.add_pick(db, source="paper", sport="hockey", home="H", away="A",
                         kickoff="2026-12-15T20:00:00Z", bet="A ИТБ 2.5",
                         prob=0.75, price=1.5)
    db.execute("UPDATE picks SET result=1, close_price=1.4 WHERE id=?", (pid,))
    pid2 = picks.add_pick(db, source="paper", sport="hockey", home="H", away="A",
                          kickoff="2026-12-15T20:00:00Z", bet="H ИТБ 3",
                          prob=0.75, price=1.5)
    db.execute("UPDATE picks SET result=0 WHERE id=?", (pid2,))
    bid = rb.add_bet(db, date="2026-12-15", sport="nhl", match="H vs A",
                     market="team", side="away_over", point="2.5",
                     stake_pct=0.01, odds=1.5, fair_prob=0.75)
    rb.settle_bet(db, bid, "won", closing=1.4)
    db.commit()
    settle_loop.evening_settle(db, now=NOW)
    rows = {r["team_side"]: (r["n"], r["won"]) for r in db.execute(
        "SELECT team_side, COUNT(*) n, SUM(CASE WHEN result='won' THEN 1 ELSE 0 END) won "
        "FROM team_total_bets WHERE is_team_total=1 GROUP BY team_side")}
    assert rows["away"] == (2, 2)     # picks away won + real away won
    assert rows["home"] == (1, 0)
    clv = db.execute("SELECT clv FROM team_total_bets WHERE source='real'").fetchone()
    assert abs(clv["clv"] - (1.5 / 1.4 - 1)) < 1e-9
    # идемпотентность: повторный settle не дублирует
    settle_loop.evening_settle(db, now=NOW)
    assert db.execute("SELECT COUNT(*) c FROM team_total_bets").fetchone()["c"] == 3
