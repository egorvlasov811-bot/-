"""Авто-аудит по CLV: рекомендации по когортам n≥30, паттерны, CLI."""
import json
from datetime import datetime, timezone

from footy import auto_audit, cli, real_bets as rb

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _bets(db, n, wins, sport="NHL", market="totals", odds=1.6, closing=1.7,
          prob=0.6):
    day = NOW.date().isoformat()
    for i in range(n):
        bid = rb.add_bet(db, date=day, sport=sport, match=f"{sport}{i} vs O{i}",
                         market=market, side="over", point="5.5", stake_pct=0.005,
                         odds=odds, fair_prob=prob, actual_result="open", now=NOW)
        rb.settle_bet(db, bid, "won" if i < wins else "lost", closing=closing, now=NOW)


def test_audit_recommendations_by_cohort(tmp_path):
    db = rb.connect(str(tmp_path / "a.db"))
    _bets(db, 35, 20, prob=0.6)                       # NHL totals: CLV −5.9%, n=35
    _bets(db, 30, 18, sport="NBA", market="ml", odds=1.7, closing=1.6, prob=0.62)
    _bets(db, 5, 3, sport="NHL", market="ml", odds=2.1, closing=2.2, prob=0.5)
    rep = auto_audit.audit(db, days=30, now=NOW)
    assert rep["settled"] == 70
    by = {c["cohort"]: c for c in rep["cohorts"]}
    nhl = by["NHL totals 1.5–2.0"]
    assert nhl["n"] == 35 and nhl["clv"] < 0
    assert nhl["recommendation"] == "снизить уверенность на 5 п.п."   # ceil(5.9)=6 → потолок 5
    assert by["NBA ml 1.5–2.0"]["recommendation"].startswith("можно повысить объём")
    assert "недостаточно данных" in by["NHL ml 2.0–3.0"]["recommendation"]
    assert "overconfident" in rep["summary"] and "снизить вероятности на 5 п.п." in rep["summary"]
    # значимый паттерн (winrate 57% против модели 60%, n=35) включён в рекомендации
    assert any("паттерн" in r for r in rep["recommendations"])
    text = auto_audit.render(rep)
    assert "АВТО-АУДИТ МОДЕЛИ" in text and "авто-ставок нет" in text


def test_audit_empty_and_positive_only(tmp_path):
    db = rb.connect(str(tmp_path / "a.db"))
    rep = auto_audit.audit(db, days=30, now=NOW)
    assert rep["settled"] == 0 and "Значимых отрицательных" in rep["summary"]
    _bets(db, 30, 18, odds=1.7, closing=1.6, prob=0.62)   # CLV +6.25%
    rep = auto_audit.audit(db, days=30, now=NOW)
    assert "Значимых отрицательных" in rep["summary"]
    assert any("повысить объём" in r for r in rep["recommendations"])


def test_cli_auto_audit_json_and_text(tmp_path, capsys):
    path = str(tmp_path / "a.db")
    db = rb.connect(path)
    _bets(db, 35, 20, prob=0.6)
    db.close()
    rc = cli.main(["auto-audit", "--days", "30", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "АВТО-АУДИТ МОДЕЛИ" in out and "снизить уверенность" in out
    rc = cli.main(["auto-audit", "--days", "30", "--json", "--db", path])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and rep["settled"] == 35 and rep["cohorts"]
