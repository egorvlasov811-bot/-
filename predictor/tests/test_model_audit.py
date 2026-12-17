"""Прозрачность: входные данные модели + аудит (reliability/CLV/калибровка).
Только чтение БД — 0 запросов к API (офлайн-гард conftest)."""
import json
from datetime import datetime, timezone

from footy import cli, dashboard, model_audit as ma, picks

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def test_inputs_counts_and_sources(tmp_path):
    from footy import hockey_journal as hj
    db = hj.connect(str(tmp_path / "i.db"))
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, 'H', 'A', '2026-12-17T20:00:00Z')", (NOW.isoformat(),))
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .6, 1.7, 1.65)")
    db.execute("INSERT INTO nhl_results (game_id, hg, ag) VALUES (7, 3, 1)")
    db.commit()
    inp = ma.inputs(db)
    hockey = next(s for s in inp["sports"] if s["sport"] == "hockey")
    assert hockey["snapshots"] == 1 and hockey["lines"] == 1 and hockey["results"] == 1
    assert hockey["last_snapshot"].startswith(NOW.isoformat()[:16])
    assert "Shin" in hockey["line_source"] and "line-shopping" in hockey["price_source"]
    assert "NHL API" in hockey["results_source"] and "вратари" in hockey["features"]
    assert inp["schedule"] and inp["credits_policy"]
    assert len(inp["sports"]) == 3


def test_reliability_and_overconfidence(tmp_path):
    db = picks.connect(str(tmp_path / "r.db"))
    for i in range(40):                      # бакет 80–90: заявлено 85%, факт 0%
        db.execute("INSERT INTO picks (created_at, source, sport, home, away, kickoff, "
                   "bet, grp, prob, price, result) VALUES "
                   "('2026-12-01T00:00:00+00:00', 'sandbox', 'hockey', 'H', 'A', "
                   "'2026-12-02T00:00:00Z', 'Победа H', 'outcome', 0.85, 1.3, 0)")
    for i in range(10):                      # бакет 60–70: заявлено 65%, факт 70%
        db.execute("INSERT INTO picks (created_at, source, sport, home, away, kickoff, "
                   "bet, grp, prob, price, result) VALUES "
                   "('2026-12-01T00:00:00+00:00', 'sandbox', 'hockey', 'H', 'A', "
                   "'2026-12-02T00:00:00Z', 'ТБ 5.5', 'goals', 0.65, 1.8, ?)",
                   (1 if i < 7 else 0,))
    db.commit()
    rel = ma.reliability(db)
    by = {b["bucket"]: b for b in rel}
    assert by["80–90%"]["n"] == 40 and by["80–90%"]["significant"]
    assert abs(by["80–90%"]["delta_pp"] - (-85)) < 1e-6
    assert abs(by["60–70%"]["actual"] - 0.7) < 1e-9
    rep = ma.audit(db, now=NOW)
    assert any(b["bucket"] == "80–90%" for b in rep["overconfident_buckets"])
    assert rep["calibrated"] is False and rep["calibration_params"] == []
    assert rep["clv"]["total"]["n"] == 0
    text = ma.render(rep, ma.inputs(db))
    assert "ВХОДНЫЕ ДАННЫЕ" in text and "АУДИТ МОДЕЛИ" in text
    assert "Overconfident-бакеты" in text and "80–90%" in text


def test_cli_and_dashboard_payload(tmp_path, capsys):
    path = str(tmp_path / "c.db")
    picks.connect(path).close()
    rc = cli.main(["model-audit", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "ВХОДНЫЕ ДАННЫЕ" in out and "АУДИТ МОДЕЛИ" in out
    rc = cli.main(["model-audit", "--json", "--db", path])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and "inputs" in rep and "audit" in rep
    d = dashboard.collect(path)
    assert "inputs" in d and "model_audit" in d
    from footy import web
    html = open(web.DASHBOARD, encoding="utf-8").read()
    assert 'id="inputs"' in html and 'id="ma-rel"' in html
    assert "Входные данные + Аудит модели" in html
