"""4 фичи сравнения с внешней моделью (19.12): форма L10/L5 + бейджи 🔥/❄️,
динамические коридоры цен (гейт decide/premium + display preliminary),
B2B/travel и стоп-команды — shadow-предупреждения. EV/prob/blend не меняются."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from footy import dashboard, model_audit as ma, preliminary_picks as pp, team_form, vbank

NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)


def test_result_form_windows_and_streak(tmp_path):
    from footy import advice_journal as aj
    db = aj.connect(str(tmp_path / "rf.db"))
    from footy import hockey_journal as hj
    db.executescript(hj.SCHEMA)
    # старты по убыванию: последние 3 — поражения, затем 3 победы
    outcomes = [(2, 3), (1, 4), (0, 2), (3, 1), (4, 2), (5, 0)]
    for i, (hg, ag) in enumerate(outcomes):
        day = (NOW - timedelta(days=i + 1)).date().isoformat()
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   (day + "T18:00:00+00:00", i, "H", "A", day + "T20:00:00Z"))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (i, hg, ag, "OT" if i < 2 else "REG"))
    db.commit()
    # последняя строка формы с NULL-колонками должна освежиться UPDATE-ом
    db.executescript(team_form.SCHEMA)
    db.execute("INSERT INTO nhl_team_form (team, taken_at) VALUES ('H', ?)",
               (NOW.isoformat(),))
    db.commit()
    f = team_form.result_form(db)["H"]
    assert f["losing_streak"] == 3
    assert f["win_rate_l5"] == pytest.approx(2 / 5)
    assert f["win_rate_l10"] == pytest.approx(3 / 6)
    assert f["ot_rate_l5"] == pytest.approx(2 / 5)
    row = team_form.latest(db, "H", NOW)
    assert row["losing_streak"] == 3
    assert row["win_rate_l5"] == pytest.approx(2 / 5)
    assert row["win_rate_l10"] == pytest.approx(3 / 6)
    db.close()


def test_fill_writes_l5_and_gsax_l5_null(tmp_path):
    from test_team_form import _FakeNhl, _FakePuck, _games, HOME, AWAY, START
    from footy import hockey_journal as hj
    db = hj.connect(str(tmp_path / "f.db"))
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, ?, ?, ?)", (NOW.isoformat(), HOME, AWAY, START))
    db.commit()
    team_form.fill(db, [{"home": HOME, "away": AWAY, "start": START}], now=NOW,
                   nhl=_FakeNhl(_games()), moneypuck=_FakePuck())
    h = team_form.latest(db, HOME, NOW)
    assert h["pdo_l5"] == h["last5_pdo"]          # L5 PDO из того же NHL Stats
    assert h["gsax60_l5"] is None                # MoneyPuck: только сезонный GSAx
    assert h["win_rate_l10"] is None or 0 <= h["win_rate_l10"] <= 1
    db.close()


def _formrow(db, team, when, **cols):
    db.executescript(team_form.SCHEMA)
    base = {"team": team, "taken_at": when.isoformat()}
    base.update(cols)
    keys = ", ".join(base)
    ph = ", ".join("?" for _ in base)
    db.execute(f"INSERT OR REPLACE INTO nhl_team_form ({keys}) VALUES ({ph})",
               tuple(base.values()))
    db.commit()


def test_form_badges_fatigue_stop_display_only(tmp_path):
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    base = {p["label"]: p["ev"] for p in pp.collect_picks(db, now=PNOW)}
    _formrow(db, "Колорадо", PNOW, win_rate_l10=0.5, win_rate_l5=0.8,
             b2b_flag=1, travel_km=1500.0, losing_streak=3)
    legs = pp.collect_picks(db, now=PNOW)
    assert all(p["ev"] == base[p["label"]] for p in legs)   # EV не тронут
    leg = next(p for p in legs if p["home"] == "Колорадо" and p["market"] == "ml")
    assert leg["form_l10"] == 0.5 and leg["form_l5"] == 0.8
    assert leg["is_fatigued"] is True and leg["fatigue_reason"] == "B2B+travel 1500км"
    assert leg["losing_streak"] == 3 and leg["is_stopping_team"] is True
    text = pp.render(legs)
    assert "📊 форма L10/L5: 50%/80% 🔥 горячая форма" in text
    assert "😴 усталость: B2B+travel 1500км" in text
    assert "🛑 стоп-команда (3 поражения подряд)" in text
    _formrow(db, "Колорадо", PNOW, win_rate_l10=0.5, win_rate_l5=0.3)
    assert "❄️ холодная форма" in pp.render(pp.collect_picks(db, now=PNOW))
    _formrow(db, "Колорадо", PNOW, win_rate_l10=0.5, win_rate_l5=0.5)
    assert "форма L10/L5" not in pp.render(pp.collect_picks(db, now=PNOW))
    db.close()


def test_corridor_rules():
    db = vbank.connect(":memory:")
    assert vbank.check_price_corridor("regsp", "home", 1.30, db) is False
    assert vbank.check_price_corridor("regsp", "home", 1.50, db) is True
    assert vbank.check_price_corridor("regsp", "away", 1.78, db) is True
    assert vbank.check_price_corridor("regsp", "away", 1.80, db) is False
    assert vbank.check_price_corridor("ml", "home", 1.70, db) is False
    assert vbank.check_price_corridor("team", "away_over", 1.70, db) is False
    assert vbank.check_price_corridor("totals", "over", 1.90, db) is True  # нет коридора
    assert vbank.check_price_corridor("regsp", "home", None, db) is True
    assert vbank.corridor_bounds("regsp", "home", db) == (1.40, 1.78)
    db.close()


def test_fatigue_and_stopping_rules():
    assert vbank.is_fatigued(1, 1500) is True
    assert vbank.is_fatigued(0, 1500) is False
    assert vbank.is_fatigued(0, 2100) is True
    assert vbank.is_fatigued(1, 900) is False
    assert vbank.is_fatigued(None, None) is False
    assert vbank.is_stopping_team(3) is True
    assert vbank.is_stopping_team(2) is False
    assert vbank.is_stopping_team(None) is False


def _cand(db, ko, padj, price):
    ref = json.dumps({"k": "us", "conf": True, "key": ["regsp", "home", "0"]})
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
               "grp, sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "NHL", "H", "A", "Фора H 0 (осн. время)", "goals",
                "hockey", padj, padj, price, "pari", padj * price - 1, ref,
                NOW.isoformat(), "ru"))
    db.commit()


def _reset(db):
    db.execute("DELETE FROM coupons")
    db.execute("UPDATE vbank_cands SET used=0")
    db.commit()


def test_sandbox_corridor_gate(tmp_path):
    db = vbank.connect(str(tmp_path / "s.db"))
    ko = (NOW + timedelta(hours=2)).isoformat()
    _cand(db, ko, 0.80, 1.35)      # EV +8%, но вне коридора фор 1.40-1.78
    assert vbank.decide(db, NOW) == 0
    _reset(db)
    db.execute("UPDATE vbank_cands SET price=1.50, ev=0.80*1.50-1")
    db.commit()
    assert vbank.decide(db, NOW) == 1
    db.close()


def _cand2(db, ko, padj, price, bet, key):
    ref = json.dumps({"k": "us", "conf": True, "key": key})
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
               "grp, sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "NHL", "H", "A", bet, "goals",
                "hockey", padj, padj, price, "pari", padj * price - 1, ref,
                NOW.isoformat(), "ru"))
    db.commit()


def test_used_flag_respects_corridor(tmp_path):
    db = vbank.connect(str(tmp_path / "u.db"))
    ko = (NOW + timedelta(hours=2)).isoformat()
    _cand2(db, ko, 0.80, 1.20, "Фора H 0 (осн. время)", ["regsp", "home", "0"])
    assert vbank.decide(db, NOW) == 0
    assert db.execute("SELECT used FROM vbank_cands").fetchone()[0] == 0
    db.execute("UPDATE vbank_cands SET price=1.50, ev=0.80*1.50-1")
    db.commit()
    assert vbank.decide(db, NOW) == 1
    assert db.execute("SELECT used FROM vbank_cands").fetchone()[0] == 1
    db.close()


def test_sgp_leak_closed_and_used_per_leg(tmp_path):
    """Нога вне коридора не попадает в same-game комбо и не получает used=1;
    used=1 ставится только поставленной ноге, а не всему матчу."""
    db = vbank.connect(str(tmp_path / "sgp.db"))
    ko = (NOW + timedelta(hours=2)).isoformat()
    day = ko[:10]
    _cand2(db, ko, 0.68, 1.50, "Фора H 0 (осн. время)", ["regsp", "home", "0"])
    _cand2(db, ko, 0.95, 1.20, "Фора A +1.5 (осн. время)", ["regsp", "away", "1.5"])
    db.execute("INSERT INTO vbank_joint (day, home, away, bet_a, bet_b, joint, ts) "
               "VALUES (?,?,?,?,?,?,?)",
               (day, "H", "A", "Фора A +1.5 (осн. время)", "Фора H 0 (осн. время)",
                0.7, NOW.isoformat()))
    db.commit()
    assert vbank.decide(db, NOW) == 0          # EV одинара 2% < 5%, комбо закрыто
    assert db.execute("SELECT COUNT(*) FROM coupons WHERE note='sgp'").fetchone()[0] == 0
    used = {r["bet"]: r["used"] for r in db.execute("SELECT bet, used FROM vbank_cands")}
    assert used["Фора A +1.5 (осн. время)"] == 0   # вне коридора — не помечена
    assert used["Фора H 0 (осн. время)"] == 0      # не поставлена — не помечена
    db.close()


def test_premium_used_flag_in_corridor(tmp_path):
    db = vbank.connect(str(tmp_path / "pu.db"))
    ko = (NOW + timedelta(minutes=40)).isoformat()
    _cand(db, ko, 0.85, 1.50)
    assert vbank.premium_decide(db, NOW) == 1
    assert db.execute("SELECT used FROM vbank_cands").fetchone()[0] == 1
    db.close()


def test_premium_corridor_gate_and_board(tmp_path):
    db = vbank.connect(str(tmp_path / "p.db"))
    # борд зеркалит kickoff > РЕАЛЬНОГО now, окно премиума T-60…T-10 от него
    # же — decide и борд в этом тесте живут от реального now, не от якоря NOW
    rn = datetime.now(timezone.utc)
    ko = (rn + timedelta(minutes=40)).isoformat()
    _cand(db, ko, 0.85, 1.35)
    assert vbank.premium_decide(db, rn) == 0
    b = dashboard._premium_board(db, ma.rules(db))
    leg = b["windows"][0]["legs"][0]
    assert leg["price_in_corridor"] is False and leg["premium"] is False
    assert leg["corridor_min"] == 1.40 and leg["corridor_max"] == 1.78
    _reset(db)
    db.execute("UPDATE vbank_cands SET price=1.50, ev=0.85*1.50-1")
    db.commit()
    assert vbank.premium_decide(db, rn) == 1
    db.close()
