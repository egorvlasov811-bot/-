"""Дневная экспозиция с корреляцией: формула портфеля, лимит/стоп, CLI,
дашборд и бейдж. Только риск-слой — EV/вероятности не трогаются."""
import json
import math
from datetime import datetime, timezone

from footy import cli, dashboard, exposure as ex, real_bets as rb

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
DAY = NOW.date().isoformat()


def _bets(db, n, sport="NBA", market="team", side="home_over", stake=0.01,
          day=DAY, now=NOW):
    for i in range(n):
        rb.add_bet(db, date=day, sport=sport, match=f"H{i} vs A{i}", market=market,
                   side=side, point="110.5", stake_pct=stake, odds=1.7,
                   fair_prob=0.6, actual_result="open", now=now)


def test_effective_formula():
    b = lambda s, m, sd: {"sport": s, "market": m, "side": sd, "stake_pct": 0.01}
    same = [b("NBA", "team", "home_over"), b("NBA", "team", "away_over")]
    assert abs(ex.effective(same) - math.sqrt(0.0001 * 2 + 2 * 0.5 * 0.0001)) < 1e-12
    diff_market = [b("NBA", "team", "home_over"), b("NBA", "totals", "over")]
    assert abs(ex.effective(diff_market) - math.sqrt(0.0002 + 2 * 0.2 * 0.0001)) < 1e-12
    cross = [b("NBA", "team", "home_over"), b("NHL", "team", "home_over")]
    assert abs(ex.effective(cross) - math.sqrt(0.0002)) < 1e-12
    assert ex.effective([]) == 0.0


def test_report_limit_warn_exceeded(tmp_path):
    db = rb.connect(str(tmp_path / "e.db"))
    _bets(db, 10)                       # 10 × 1% ИТБ over одного дня
    rep = ex.report(db, date=DAY, now=NOW)
    assert rep["n"] == 10 and abs(rep["total_pct"] - 0.10) < 1e-9
    # sqrt(10·0.01² + 2·C(10,2)·0.5·0.01²) = sqrt(0.0055) ≈ 7.42%
    assert abs(rep["eff_pct"] - math.sqrt(0.0055)) < 1e-9
    assert rep["exceeded"] and rep["warn"] and rep["limit_pct"] == 0.05
    assert "ПРЕВЫШЕН" in ex.render(rep)
    assert "⛔" in ex.badge(rep)
    # 6 ставок → 4.58%: близко к лимиту (≥80% от 5%), но не превышен
    from footy import picks
    path2 = str(tmp_path / "e2.db")
    picks.connect(path2).close()        # таблица settings
    db2 = rb.connect(path2)
    _bets(db2, 6)
    rep2 = ex.report(db2, date=DAY, now=NOW)
    assert rep2["warn"] and not rep2["exceeded"]
    assert "⚠️" in ex.badge(rep2)
    # лимит из settings
    db2.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('exposure_limit', '0.10')")
    db2.commit()
    rep3 = ex.report(db2, date=DAY, now=NOW)
    assert rep3["limit_pct"] == 0.10 and not rep3["exceeded"]


def test_report_stop_and_empty(tmp_path):
    from footy import picks
    db = picks.connect(str(tmp_path / "s.db"))
    rb.connect(str(tmp_path / "s.db")).close()
    rep = ex.report(db, date=DAY, now=NOW)
    assert rep["n"] == 0 and rep["eff_pct"] == 0 and ex.badge(rep) == ""
    for _ in range(2):
        db.execute("INSERT INTO coupons (created_at, source, stake, price, result) "
                   "VALUES (?, 'value', 100, 1.9, 0)", (NOW.isoformat(),))
    db.commit()
    rep = ex.report(db, date=DAY, now=NOW)
    assert rep["stopped"] and "СТОП" in ex.render(rep)


def test_vbank_source(tmp_path):
    from footy import vbank
    db = vbank.connect(str(tmp_path / "v.db"))
    cur = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                     "VALUES (?, 'bank', 100, 1.9, 'single')", (NOW.isoformat(),))
    db.execute("INSERT INTO picks (created_at, source, coupon_id, sport, home, away, "
               "kickoff, bet, grp, prob, price) VALUES (?, 'bank', ?, 'hockey', 'H', 'A', "
               "'2026-12-17T20:00:00Z', 'ТБ 5.5', 'goals', 0.6, 1.9)",
               (NOW.isoformat(), cur.lastrowid))
    db.commit()
    rep = ex.report(db, date=DAY, source="vbank", now=NOW)
    bank = vbank.state(db)["bank"]
    assert rep["n"] == 1 and abs(rep["eff_pct"] - 100 / bank) < 1e-9
    assert rep["groups"][0]["ou"] == "over"


def test_cli_and_dashboard_payload(tmp_path, capsys):
    path = str(tmp_path / "c.db")
    db = rb.connect(path)
    # dashboard.collect считает экспозицию за РЕАЛЬНЫЙ сегодня (МСК) —
    # сеем от него, иначе тест ломается при смене даты (rollover)
    real = datetime.now(timezone.utc)
    day = real.astimezone(ex.MSK).date().isoformat()
    _bets(db, 10, day=day, now=real)
    db.close()
    rc = cli.main(["exposure", "--date", day, "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "ЭКСПОЗИЦИЯ ДНЯ" in out and "ПРЕВЫШЕН" in out
    rc = cli.main(["exposure", "--date", day, "--json", "--db", path])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and rep["n"] == 10 and rep["exceeded"]
    d = dashboard.collect(path)
    assert d["exposure"]["n"] == 10 and d["exposure"]["exceeded"]
    # бейдж дашборда рендерится только при warn/exceeded
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert 'id="exposure-badge"' in html and "EX.eff_pct" in html
