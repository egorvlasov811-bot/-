"""Спека 22.12: плашки fact-check у ног (preliminary + утренний отчёт) и блок
🎲 комбо-кандидатов из рабочих паттернов (winrate>70%, 2-3 ноги разных матчей,
кэф 2.5-3.5, EV>0) — только наблюдение, не ставка; регрессия блоков отчёта."""
from datetime import timedelta

import pytest

from footy import preliminary_picks as pp, settle_loop
from test_preliminary_picks import NOW, _db, _seed

DAY = NOW.date().isoformat()


def _form(db, team, **cols):
    names = ["team", "taken_at"] + list(cols)
    ph = ", ".join("?" * len(names))
    db.execute(f"INSERT INTO nhl_team_form ({', '.join(names)}) VALUES ({ph})",
               (team, NOW.isoformat(), *cols.values()))
    db.commit()


def test_fact_badges_b2b_travel_red(tmp_path):
    from footy import team_form
    db, _ = _db(tmp_path)
    db.executescript(team_form.SCHEMA)
    _seed(db)
    _form(db, "Колорадо", b2b_flag=1, travel_km=1500, goalie_status="confirmed")
    flags, color = pp.fact_flags(db, "Колорадо", "Айлендерс", NOW)
    assert "B2B Колорадо" in flags and "travel:1500км Колорадо" in flags
    assert color == "🔴"                      # B2B+travel>1000
    p = next(x for x in pp.collect_picks(db, now=NOW) if x["home"] == "Колорадо")
    assert p["fact_flags"] == flags and p["fact_color"] == "🔴"
    assert "🔴 [B2B Колорадо, travel:1500км Колорадо]" in pp.render([p])


def test_fact_badges_yellow_single_and_green_clean(tmp_path):
    from footy import team_form
    db, _ = _db(tmp_path)
    db.executescript(team_form.SCHEMA)
    _seed(db)
    _form(db, "Колорадо", b2b_flag=0, travel_km=600, goalie_status="confirmed")
    flags, color = pp.fact_flags(db, "Колорадо", "Айлендерс", NOW)
    assert flags == ["travel:600км Колорадо"] and color == "🟡"
    db.execute("UPDATE nhl_team_form SET travel_km=100 WHERE team='Колорадо'")
    db.commit()
    flags, color = pp.fact_flags(db, "Колорадо", "Айлендерс", NOW)
    assert flags == [] and color == "🟢"


def _combo_legs(db, price):
    start = (NOW + timedelta(hours=5)).isoformat()
    for i, (h, a) in enumerate((("PHI", "CBJ"), ("NYI", "NYR"), ("EDM", "CGY")), 10):
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?,?)", (i, NOW.isoformat(), i, h, a, start))
        db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
                   "point, price, prob, model, ev, confidence) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (i, i, f"ТМ 7.5 {h}", "totals", "under", "7.5", price,
                    0.8, 0.8, 0.8 * price - 1, "можно (маржа Пари)"))
    db.commit()


def _pats(monkeypatch):
    monkeypatch.setattr(settle_loop, "working_patterns",
                        lambda db, days=7, now=None: [
                            {"market": "totals", "side": "under", "winrate": 0.89,
                             "n": 10, "avg_price": 1.4, "avg_ev": 0.1, "label": "ТМ"}])


def test_combo_assembled_from_three_working_legs(tmp_path, monkeypatch):
    db, _ = _db(tmp_path)
    _seed(db)
    _combo_legs(db, 1.4)                      # 1.4^3 = 2.744 ∈ [2.5, 3.5]
    _pats(monkeypatch)
    combos = settle_loop.build_combo_candidates(db, DAY, now=NOW)
    assert len(combos) == 1
    c = combos[0]
    assert len(c["legs"]) == 3
    assert c["odds"] == pytest.approx(2.74, abs=0.01)
    assert c["joint"] == pytest.approx(0.512)
    assert c["ev"] > 0
    text = settle_loop.render_combo_candidates(combos)
    assert "🎲 Комбо-кандидаты (из рабочих паттернов):" in text
    assert "joint p=51%" in text and "кэф 2.74" in text


def test_combo_low_odds_not_shown(tmp_path, monkeypatch):
    db, _ = _db(tmp_path)
    _seed(db)
    _combo_legs(db, 1.3)                      # 1.3^3 = 2.197 < 2.5
    _pats(monkeypatch)
    assert settle_loop.build_combo_candidates(db, DAY, now=NOW) == []
    assert "— пока нет" in settle_loop.render_combo_candidates([])


def test_nba_fact_flags_no_goalie(tmp_path):
    from footy import team_form
    db, _ = _db(tmp_path)
    db.executescript(team_form.NBA_SCHEMA)
    _seed(db)
    db.execute("INSERT INTO nba_team_form (team, taken_at, b2b_flag, losing_streak) "
               "VALUES ('Бостон', ?, 1, 4)", (NOW.isoformat(),))
    db.commit()
    p = next(x for x in pp.collect_picks(db, now=NOW) if x["sport"] == "nba")
    assert "B2B Бостон" in p["fact_flags"] and "streak:4 Бостон" in p["fact_flags"]
    assert not any(f.startswith("goalie:") for f in p["fact_flags"])
    assert p["fact_color"] == "🔴"


def test_report_blocks_regression(tmp_path):
    from footy import picks
    db, path = _db(tmp_path)
    picks.connect(path).close()   # миграции picks (close_price и т.д.)
    _seed(db)
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert "combo_candidates" in rep and "shadow_cats" in rep
    text = settle_loop.render_report(rep)
    assert "👁️ Shadow-советы по категориям:" in text
    assert "🎲 Комбо-кандидаты" in text
