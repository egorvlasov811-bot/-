"""Автопарсер травм NHL (ESPN injury-report, мок): строки source='auto' в
nhl_injuries, гейт ⛔ для OUT-звезды и бейдж «под вопросом» для GDT/day-to-day,
p/EV не меняются, сбой источника не ломает снимок. Офлайн (гард conftest)."""
from datetime import datetime, timedelta, timezone

from footy import hockey_factors as hf, hockey_journal as hj, injury_report
from footy import preliminary_picks as pp
from footy.data.nhl import NhlGame

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
START = "2026-12-18T00:30:00Z"
HOME, AWAY = "New Jersey Devils", "Toronto Maple Leafs"


def _payload():
    return {"injuries": [
        {"displayName": HOME, "injuries": [
            {"status": "Out", "date": "2026-12-17T05:00Z",
             "athlete": {"displayName": "Star Player"}},
            {"status": "Injured Reserve", "date": "2026-12-10T05:00Z",
             "athlete": {"displayName": "Role Guy"}}]},
        {"displayName": AWAY, "injuries": [
            {"status": "Day-To-Day", "date": "2026-12-17T05:00Z",
             "athlete": {"displayName": "Question Star"}}]},
        {"displayName": "Boston Bruins", "injuries": [
            {"status": "Out", "athlete": {"displayName": "Not In Window"}}]},
    ]}


def _db(tmp_path):
    db = hf.connect(hj.connect(str(tmp_path / "inj.db")))
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, ?, ?, ?)", (NOW.isoformat(), HOME, AWAY, START))
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .70, 1.5, 1.5)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'Победа NJD', 'ml', 'home', '', "
               "1.5, .70, .72, .08, '')")
    db.execute("INSERT INTO nhl_top_scorers (team, player) VALUES (?,?)",
               (HOME, "Star Player"))
    db.execute("INSERT INTO nhl_top_scorers (team, player) VALUES (?,?)",
               (AWAY, "Question Star"))
    db.commit()
    return db


def _entries():
    return [{"home": HOME, "away": AWAY, "start": START, "game_id": 7}]


def test_autoparse_writes_and_dedups(tmp_path):
    db = _db(tmp_path)
    n = injury_report.fill(db, _entries(), now=NOW, get=lambda url: _payload())
    assert n == 3                       # Boston вне окна — не пишется
    rows = [dict(r) for r in db.execute(
        "SELECT team, player, status, game_id, source FROM nhl_injuries "
        "WHERE source='auto' ORDER BY player")]
    assert {r["player"] for r in rows} == {"Star Player", "Role Guy", "Question Star"}
    assert all(r["game_id"] == 7 for r in rows)
    assert injury_report.fill(db, _entries(), now=NOW, get=lambda url: _payload()) == 3
    assert db.execute("SELECT COUNT(*) c FROM nhl_injuries WHERE source='auto'"
                      ).fetchone()["c"] == 3      # дедуп по (game_id, player)
    # ручной флаг приоритетнее авто и не затирается
    hf.add_injury(db, HOME, "Manual Guy", status="out", star=True)
    injury_report.fill(db, _entries(), now=NOW, get=lambda url: _payload())
    m = db.execute("SELECT source, is_star FROM nhl_injuries WHERE player='Manual Guy'"
                   ).fetchone()
    assert m["source"] == "manual" and m["is_star"] == 1


def test_gate_and_badge_without_ev_change(tmp_path):
    db = _db(tmp_path)
    before = pp.collect_picks(db, now=NOW)[0]
    injury_report.fill(db, _entries(), now=NOW, get=lambda url: _payload())
    p = pp.collect_picks(db, now=NOW)[0]
    assert p["ev"] == before["ev"] == 0.72 * 1.5 - 1   # травма не входит в p/EV
    assert p["prob"] == before["prob"] == 0.72
    f = p["features"]
    assert {i["player"] for i in f["injuries"]["home"]} == {"Star Player", "Role Guy"}
    assert f["injury_gate"]["home"] == {"kind": "out", "player": "Star Player"}
    assert f["injury_gate"]["away"] == {"kind": "gdt", "player": "Question Star"}
    text = pp.render([p])
    assert "⛔ травма звезды — не для банка (NJD: Star Player)" in text
    assert "⚠️ звезда под вопросом (TOR: Question Star)" in text
    assert text.count("⛔") == 1          # GDT — бейдж, не гейт
    # авто-строки не входят в модель: star_out их игнорирует
    assert hf.star_out(db, HOME) is None
    hf.add_injury(db, HOME, "Manual Guy", status="out", star=True)
    assert hf.star_out(db, HOME) == "Manual Guy"


def test_source_failure_does_not_break_snapshot(tmp_path, monkeypatch):
    db = _db(tmp_path)

    def boom(url):
        raise RuntimeError("endpoint down")

    try:
        injury_report.fill(db, _entries(), now=NOW, get=boom)
        raise AssertionError("ожидали сбой источника")
    except RuntimeError:
        pass

    class _Svc:
        def upcoming(self, days=2):
            return [NhlGame(id=7, date="2026-12-18", start=START, home=HOME,
                            away=AWAY, home_abbr="NJD", away_abbr="TOR", state="FUT")]

        def analyze(self, g):
            class V:
                game = g
                model = {"ml_home": 0.7}
                line = {"ml": {"home": 1.5}}
                bets = []
                picks = []
                goalies = None
            return V()

    monkeypatch.setattr(injury_report, "fill",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert hj.snapshot_all(_Svc(), db, now=NOW) == 1   # снимок записан, сбой проглочен
