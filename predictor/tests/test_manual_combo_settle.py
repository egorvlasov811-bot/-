"""Ручные ноги origin='manual' stake=0 (20.12 вечер, матчи 21.12): evening-settle
закрывает их тем же грейдом, что и picks (hj/bj.outcome через _real_result).
Ветка combo = совместный исход одной строкой «<home|away>_win_and_<over|under>»
+ линия в point: луз любой части = луз, push части при выигрыше другой = возврат.
Целые линии regsp/team дают push (void), а не луз. Банк strategy не трогается."""
import sqlite3
from datetime import datetime, timezone

from footy import advice_journal as aj, basketball_journal as bj
from footy import hockey_journal as hj, real_bets as rb, settle_loop

NOW = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)   # 03:00 МСК 22.12
DAY = "2026-12-21"                                      # вечер settle за 21.12


def test_combo_outcome_joint():
    assert bj.outcome("combo", "away_win_and_under", "234.5", 100, 120) == 1
    assert bj.outcome("combo", "away_win_and_under", "234.5", 120, 100) == -1
    assert bj.outcome("combo", "away_win_and_under", "234.5", 100, 140) == -1
    assert bj.outcome("combo", "home_win_and_over", "234", 120, 114) == 0
    assert bj.outcome("combo", "home_win_and_over", "234", 120, 115) == 1
    assert bj.outcome("combo", "okc_win_and_under234.5", "234.5", 100, 120) is None
    assert bj.outcome("combo", "away_win_and_under", "", 100, 120) is None


def _manual(db, sport, match, market, side, point, odds, note):
    cur = db.execute(
        'INSERT INTO real_bets (created_at, date, sport, "match", market, side, point, '
        "stake_pct, odds, fair_prob, ev, actual_result, pnl, settled_at, note, origin) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (NOW.isoformat(), "2026-12-20", sport, match, market, side, point, 0.0,
         odds, None, None, "open", None, None, note, "manual"))
    return int(cur.lastrowid)


def _fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(settle_loop, "_refresh_results", lambda db: None)
    db = aj.connect(str(tmp_path / "manual.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(bj.SCHEMA)
    db.executescript(rb.SCHEMA)
    nhl = [   # (game_id, home, away, hg, ag, last_period) — reg = счёт минус ОТ-гол
        (1, "Detroit Red Wings", "Tampa Bay Lightning", 3, 2, "REG"),  # Ф2+1 = push
        (2, "Buffalo Sabres", "Los Angeles Kings", 2, 3, "OT"),        # reg 2:2
        (3, "Edmonton Oilers", "Anaheim Ducks", 4, 3, "REG"),
        (4, "Colorado Avalanche", "Seattle Kraken", 4, 2, "REG"),
        (5, "Toronto Maple Leafs", "Washington Capitals", 2, 1, "REG"),
    ]
    for gid, h, a, hg, ag, lp in nhl:
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   ("2026-12-20T18:00:00+00:00", gid, h, a, "2026-12-21T00:00:00Z"))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period) "
                   "VALUES (?,?,?,?)", (gid, hg, ag, lp))
    nba = [
        (1, "Memphis Grizzlies", "Phoenix Suns", 110, 100),
        (2, "Milwaukee Bucks", "Golden State Warriors", 100, 110),
        (3, "Atlanta Hawks", "Oklahoma City Thunder", 100, 120),
    ]
    for gid, h, a, hs, as_ in nba:
        db.execute("INSERT INTO nba_snapshots (taken_at, game_id, home, away, start) "
                   "VALUES (?,?,?,?,?)",
                   ("2026-12-20T18:00:00+00:00", gid, h, a, "2026-12-21T01:00:00Z"))
        db.execute("INSERT INTO nba_results (game_id, hs, as_) VALUES (?,?,?)",
                   (gid, hs, as_))
    ids = [
        _manual(db, "nba", "Memphis Grizzlies vs Phoenix Suns", "ml", "home", "", 1.46,
                "экспресс ×3 №24173951159, 254₽"),
        _manual(db, "nba", "Milwaukee Bucks vs Golden State Warriors", "ml", "away",
                "", 1.58, "экспресс ×3 №24173951159"),
        _manual(db, "nba", "Atlanta Hawks vs Oklahoma City Thunder", "combo",
                "away_win_and_under", "234.5", 2.85,
                "экспресс ×3 №24173951159 (комбо: победа ОКК + тотал<234.5)"),
        _manual(db, "nhl", "Detroit Red Wings vs Tampa Bay Lightning", "regsp",
                "away", "1", 1.40, "экспресс ×3 №24174204064, 200₽ (Ф2 +1)"),
        _manual(db, "nhl", "Buffalo Sabres vs Los Angeles Kings", "regsp", "home",
                "0", 1.60, "экспресс ×3 №24174204064 (Ф1 0)"),
        _manual(db, "nhl", "Edmonton Oilers vs Anaheim Ducks", "regtot", "over",
                "5.5", 1.60, "экспресс ×3 №24174204064"),
        _manual(db, "nhl", "Colorado Avalanche vs Seattle Kraken", "team",
                "home_over", "4", 1.92, "экспресс ×2 №2417429115, 200₽ (Колорадо ИТБ4)"),
        _manual(db, "nhl", "Toronto Maple Leafs vs Washington Capitals", "regsp",
                "home", "1.5", 1.50, "экспресс ×2 №2417429115 (Ф1 +1.5)"),
    ]
    db.commit()
    return db, ids


def test_manual_legs_settle_by_facts(tmp_path, monkeypatch):
    db, ids = _fixture(tmp_path, monkeypatch)
    bank_before = db.execute("SELECT COUNT(*), SUM(stake_pct) FROM real_bets "
                             "WHERE origin='strategy'").fetchone()[:]
    out = settle_loop.evening_settle(db, date=DAY, now=NOW)
    got = {r["id"]: r["result"] for r in out["real_settled"]}
    assert got == dict(zip(ids, ["won", "won", "won", "void", "void", "won",
                                 "void", "won"]))
    rows = {r["id"]: r for r in db.execute("SELECT * FROM real_bets")}
    for i in ids:
        assert rows[i]["actual_result"] == got[i]
        assert rows[i]["pnl"] == 0.0            # stake=0 — статистика, не банк
        assert rows[i]["stake_pct"] == 0.0
    # повторный settle за тот же день ничего не пересчитывает
    out2 = settle_loop.evening_settle(db, date=DAY, now=NOW)
    assert out2["real_settled"] == []
    assert {r["id"]: r["actual_result"] for r in db.execute(
        "SELECT id, actual_result FROM real_bets")} == \
        {i: rows[i]["actual_result"] for i in rows}
    assert db.execute("SELECT COUNT(*) FROM coupons").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*), SUM(stake_pct) FROM real_bets "
                      "WHERE origin='strategy'").fetchone()[:] == bank_before
    db.close()


def test_unplayed_matches_stay_open(tmp_path, monkeypatch):
    """Матчи ещё не сыграны (результатов нет) — manual-ноги остаются open."""
    monkeypatch.setattr(settle_loop, "_refresh_results", lambda db: None)
    db = aj.connect(str(tmp_path / "open.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(bj.SCHEMA)
    db.executescript(rb.SCHEMA)
    i = _manual(db, "nhl", "Buffalo Sabres vs Los Angeles Kings", "regsp", "home",
                "0", 1.60, "экспресс ×3 №24174204064 (Ф1 0)")
    db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start) "
               "VALUES (?,?,?,?,?)",
               ("2026-12-20T18:00:00+00:00", 1, "Buffalo Sabres",
                "Los Angeles Kings", "2026-12-21T00:00:00Z"))
    db.commit()
    out = settle_loop.evening_settle(db, date=DAY, now=NOW)
    assert out["real_settled"] == []
    assert db.execute("SELECT actual_result FROM real_bets WHERE id=?",
                      (i,)).fetchone()[0] == "open"
    db.close()
