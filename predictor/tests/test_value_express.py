"""Институциональные value-экспрессы (Блоки А–В ТЗ): математика, стоп-лист,
CLI footy express, Telegram daily_alerts и общий СТОП после 2 лузов."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from footy import cli, daily_alerts, express as ex, picks, value_bets as vb

# NOW/DAY — от текущей даты: place_today/find внутри берут реальные часы,
# фиксированная дата ломается при смене суток (матчи уходят в прошлое)
NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
DAY = (NOW + timedelta(days=1)).date().isoformat()


def _row(i, prob=0.58, odds=1.85, start=None, market="team", side="home_over",
         point="2.5", league="NHL", **kw):
    h, a = f"Team{i}", f"Opp{i}"
    return {"league": league, "start": start or f"{DAY}T0{i}:00:00Z",
            "home": h, "away": a, "market": market, "side": side,
            "point": point, "prob": prob, "odds": odds, "ev": prob * odds - 1, **kw}


def _db(tmp_path, rows):
    db = picks.connect(str(tmp_path / "ve.db"))
    db.executescript("""
    CREATE TABLE nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL, m_over55 REAL,
      g_home TEXT, g_away TEXT, g_confirmed INTEGER);
    CREATE TABLE nhl_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT,
      point TEXT, fair REAL, best REAL, ru REAL);
    CREATE TABLE nba_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL);
    CREATE TABLE nba_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT,
      point TEXT, fair REAL, best REAL, ru REAL);
    """)
    for i, r in enumerate(rows, 1):
        s_t = "nhl_snapshots" if r["league"] == "NHL" else "nba_snapshots"
        l_t = "nhl_lines" if r["league"] == "NHL" else "nba_lines"
        db.execute(f"INSERT INTO {s_t} (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)",
                   (i, NOW.isoformat(), i, r["home"], r["away"], r["start"]))
        db.execute(f"INSERT INTO {l_t} VALUES (?,?,?,?,?,?,?,?)",
                   (i, i, r["market"], r["side"], r["point"], r["prob"], r["odds"],
                    r["odds"] * 0.95))
    db.commit()
    return db


def test_combined_ev_and_prob_formulas():
    # (1 + EV_1) * (1 + EV_2) * (1 + EV_3) - 1
    evs = [0.073, 0.064, 0.107]
    expected = 1.073 * 1.064 * 1.107 - 1.0
    assert abs(ex.combined_ev(evs) - expected) < 1e-12
    assert abs(ex.combined_prob([0.58, 0.56]) - 0.58 * 0.56) < 1e-12


def test_leg_and_combined_ev_thresholds():
    rows = [_row(1, 0.52, 2.00),          # EV = +4.0%
            _row(2, 0.50, 2.08),          # EV = +4.0% -> общий EV = +8.16%
            _row(3, 0.50, 2.05),          # EV = +2.5% -> нога отбраковывается
            _row(4, 0.40, 2.10)]          # EV = -16% -> отбраковывается
    exps = ex.build_value_expresses(rows, now=NOW)
    assert len(exps) == 1
    assert exps[0].n_legs == 2
    assert abs(exps[0].ev - 0.0816) < 1e-9
    # порог 10%: пара с EV +8.16% отбраковывается
    assert ex.build_value_expresses(rows, min_combined_ev=0.10, now=NOW) == []


def test_max_legs_hard_cap_and_distinct_matches():
    rows = [_row(i) for i in range(1, 6)]
    exps = ex.build_value_expresses(rows, max_legs=3, now=NOW)
    assert exps and all(2 <= e.n_legs <= 3 for e in exps)
    assert {e.n_legs for e in exps} == {2, 3}
    for e in exps:
        assert len({l.match_key for l in e.legs}) == e.n_legs
    with pytest.raises(ValueError, match="4\\+ событий"):
        ex.build_value_expresses(rows, max_legs=4, now=NOW)


def test_sgp_requires_explicit_joint_probability():
    same1 = _row(1, 0.58, 1.85, market="totals", side="over", point="5.5")
    same2 = _row(1, 0.56, 1.90, market="ml", side="home", point="")
    leg1, leg2 = ex.make_value_leg(same1), ex.make_value_leg(same2)
    with pytest.raises(ValueError, match="SGP"):
        ex.combine_value_legs([leg1, leg2])
    jk = frozenset({(same1["home"], same1["away"], "totals", "over", "5.5"),
                    (same1["home"], same1["away"], "ml", "home", "")})
    exps = ex.build_value_expresses([same1, same2], now=NOW, sgp_joint={jk: 0.42})
    sgp = [e for e in exps if e.n_legs == 2]
    assert len(sgp) == 1 and abs(sgp[0].prob - 0.42) < 1e-12


def test_fractional_kelly_caps():
    # двойник с большим перевесом упирается в потолок 0.5%
    assert ex.express_stake_pct(2, 0.58 * 0.56, 1.85 * 1.90) == 0.005
    # тройник — в потолок 0.3%
    assert ex.express_stake_pct(3, 0.58 * 0.56 * 0.55, 1.85 * 1.90 * 1.90) == 0.003
    # без потолка — ровно ¼ Келли
    p, k = 0.27, 3.80
    raw = ((k - 1) * p - (1 - p)) / (k - 1) * 0.25
    assert raw < 0.005 and abs(ex.express_stake_pct(2, p, k) - raw) < 1e-12
    with pytest.raises(ValueError):
        ex.express_stake_cap(4)


def test_stop_list_cancels_whole_express():
    rows = [_row(1), _row(2), _row(3)]
    # 1. T-10 минут: матч 1 стартует через 5 минут
    r_t10 = rows + [_row(4, start=(NOW + timedelta(minutes=5)).isoformat())]
    exps = ex.build_value_expresses(r_t10, now=NOW)
    assert all(all(l.home != "Team4" for l in e.legs) for e in exps)
    # 2. Травма ключевого игрока
    rows_inj = [_row(1, injured=True), _row(2), _row(3)]
    exps = ex.build_value_expresses(rows_inj, now=NOW)
    assert all(all(l.home != "Team1" for l in e.legs) for e in exps)
    # 3. Падение кэфа (decayed)
    dec = [{"home": "Team2", "away": "Opp2", "market": "team", "side": "home_over",
            "point": "2.5", "decay_from": 1.90, "ev": -0.05}]
    exps = ex.build_value_expresses(rows, now=NOW, decayed=dec)
    assert all(all(l.home != "Team2" for l in e.legs) for e in exps)
    # 4. Общая проверка аннулирования всего экспресса при одной ноге в стоп-листе
    exps = ex.build_value_expresses(rows, now=NOW)
    assert ex.express_stopped(exps[0].legs, now=NOW + timedelta(hours=16))


def test_cli_express_command(tmp_path, capsys):
    rows = [_row(1), _row(2, 0.56, 1.90), _row(3, 0.54, 2.05),
            _row(4, 0.52, 2.05, league="NBA")]
    db = _db(tmp_path, rows)
    db.close()
    path = str(tmp_path / "ve.db")
    rc = cli.main(["express", "--max-legs", "3", "--min-combined-ev", "0.06",
                   "--sport", "nhl", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "Тип" in out and "Общий Кэф" in out and "Общий EV" in out
    assert "Team4" not in out                     # фильтр --sport nhl
    assert "Ставка" in out and "0.30% банка" in out

    rc = cli.main(["express", "--max-legs", "4", "--sport", "nhl", "--db", path])
    assert rc == 1 and "4+ событий запрещены" in capsys.readouterr().err

    rc = cli.main(["express", "--sport", "nhl", "--db", path, "--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data and all(d["n_legs"] in (2, 3) for d in data)
    assert all(d["ev"] >= 0.06 for d in data)


def test_daily_alerts_telegram_block(tmp_path):
    rows = [_row(1), _row(2, 0.56, 1.90), _row(3, 0.54, 2.05)]
    db = _db(tmp_path, rows)
    exps = vb.find_value_expresses(db, now=NOW)
    text = daily_alerts.render(vb.find(db, now=NOW), expresses=exps)
    assert "💎 *Рекомендуемые двойники/комбо*" in text
    assert "💎 *Двойник (EV: +14.2%)*" in text
    assert "1️⃣" in text and "2️⃣" in text and "3️⃣" in text
    assert "📊 *Итоговый кэф:* 3.52 | *Общая вероятность:* 32.5%" in text
    assert "💰 *Рекомендуемая ставка:* 0.5% банка" in text
    sent = []
    vb.place_today(db, bank=20000, now=NOW)
    daily_alerts.send_daily_picks(db, lambda c, t: sent.append(t), [42], now=NOW)
    assert len(sent) == 1 and "💎 *Рекомендуемые двойники/комбо*" in sent[0]
    db.close()


def test_stop_after_two_losses_counts_express_plus_single(tmp_path):
    rows = [_row(1), _row(2, 0.56, 1.90)]
    db = _db(tmp_path, rows)
    assert vb.place_today(db, bank=20000, now=NOW) == 2
    assert vb.place_expresses(db, bank=20000, now=NOW) == 1
    # один луз ординара — ещё играем
    db.execute("UPDATE coupons SET result=0.0, payout=0.0 WHERE note='value' AND id="
               "(SELECT MIN(id) FROM coupons WHERE note='value')")
    db.commit()
    assert not vb._stopped_today(db, NOW.date().isoformat())
    # второй луз подряд — экспресс -> день закрыт и для ординаров, и для экспрессов
    db.execute("UPDATE coupons SET result=0.0, payout=0.0 WHERE note='express2'")
    db.commit()
    assert vb._stopped_today(db, NOW.date().isoformat())
    assert vb.place_today(db, bank=20000, now=NOW) == 0
    assert vb.place_expresses(db, bank=20000, now=NOW) == 0
    db.close()
