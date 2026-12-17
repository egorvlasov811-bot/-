"""pattern_finder: residuals факт−модель по когортам, значимость только n≥30."""
import json
from datetime import datetime, timezone

from footy import cli, pattern_finder as pf, real_bets as rb

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _bets(db, n, wins, prob, sport="NHL", market="team", odds=1.65):
    day = NOW.date().isoformat()
    for i in range(n):
        bid = rb.add_bet(db, date=day, sport=sport, match=f"H{i} vs A{i}",
                         market=market, side="home_over", point="2.5",
                         stake_pct=0.005, odds=odds, fair_prob=prob,
                         actual_result="open", now=NOW)
        rb.settle_bet(db, bid, "won" if i < wins else "lost", closing=1.7, now=NOW)


def test_patterns_significant_only_n30(tmp_path):
    db = rb.connect(str(tmp_path / "p.db"))
    _bets(db, 32, 23, prob=0.67)        # факт 72%, модель 67% → недооценка 5 п.п.
    _bets(db, 20, 15, prob=0.60, sport="NBA", market="ml")   # n<30
    pats = pf.find(db, days=90, now=NOW)
    by = {p["cohort"]: p for p in pats}
    nhl = by["ИТБ NHL 1.5–2.0"]
    assert nhl["significant"] and nhl["n"] == 32
    assert abs(nhl["win_rate"] - 23 / 32) < 1e-9
    assert "недооценка на 5 п.п." in nhl["note"]
    assert not by["ML NBA 1.5–2.0"]["significant"]
    assert "недостаточно данных" in by["ML NBA 1.5–2.0"]["note"]
    text = pf.render(pats)
    assert "фактический winrate 72%, модель 67%" in text and "недооценка" in text


def test_patterns_noise_and_overestimation(tmp_path):
    db = rb.connect(str(tmp_path / "p.db"))
    _bets(db, 40, 24, prob=0.62)        # факт 60% vs модель 62% → −2 п.п. (граница)
    _bets(db, 40, 20, prob=0.60, sport="NBA", market="totals")   # 50% vs 60% → переоценка
    pats = pf.find(db, days=90, now=NOW)
    by = {p["cohort"]: p for p in pats}
    assert by["ИТБ NHL 1.5–2.0"]["significant"]      # |−0.02| ≥ 0.02
    assert "переоценка на 10 п.п." in by["Тотал NBA 1.5–2.0"]["note"]


def test_cli_find_patterns(tmp_path, capsys):
    path = str(tmp_path / "p.db")
    db = rb.connect(path)
    _bets(db, 32, 23, prob=0.67)
    db.close()
    rc = cli.main(["find-patterns", "--days", "90", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "ПАТТЕРНЫ" in out and "недооценка" in out
    rc = cli.main(["find-patterns", "--json", "--db", path])
    pats = json.loads(capsys.readouterr().out)
    assert rc == 0 and pats[0]["significant"]
