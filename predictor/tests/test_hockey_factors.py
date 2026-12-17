"""Факторы НХЛ: star_out (−10% + SKIP), goalie PROJECTED (−6%), b2b (−4%).
Применяются к модельной вероятности до сверки с линией; линия/padj не трогаются."""
import io
import json
import types
from datetime import datetime, timedelta, timezone

import pytest

from footy import cli, hockey_factors as hf
from footy.data.goalies import Goalie

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)


def _view(ml_home=0.60, goalies=None, b2b=(False, False)):
    return types.SimpleNamespace(
        model={"ml_home": ml_home}, warnings=[],
        game=types.SimpleNamespace(home="Boston Bruins", away="Toronto Maple Leafs",
                                   home_abbr="BOS", away_abbr="TOR"),
        goalies=goalies, b2b=b2b)


def test_star_out_manual_flag_and_skip(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_HOCKEY_FACTORS", "1")
    db = hf.connect(str(tmp_path / "f.db"))
    hf.add_injury(db, "Boston Bruins", "David Pastrnak", status="out", star=True, now=NOW)
    v = _view()
    f = hf.apply(v, db=db, now=NOW)
    assert f["skip"] is True
    assert f["mult"]["home"] == hf.STAR_OUT_MULT and f["mult"]["away"] == 1.0
    p = 0.60 * 0.90
    assert v.model["ml_home"] == pytest.approx(p / (p + 0.40))
    assert any("SKIP" in w for w in v.warnings)
    assert any("Pastrnak" in w for w in v.warnings)


def test_star_out_by_top_scorer_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_HOCKEY_FACTORS", "1")
    db = hf.connect(str(tmp_path / "f.db"))
    hf.add_injury(db, "Boston Bruins", "David Pastrnak", status="out", now=NOW)  # без --star
    db.execute("INSERT INTO nhl_top_scorers VALUES ('Boston Bruins', 'David Pastrnak', "
               "20, '20252026', ?)", (NOW.isoformat(),))
    db.commit()
    assert hf.star_out(db, "Boston Bruins", now=NOW) == "David Pastrnak"
    # не топ-бомбардир — фактора нет
    db.execute("UPDATE nhl_injuries SET player='Other Player'")
    db.commit()
    assert hf.star_out(db, "Boston Bruins", now=NOW) is None


def test_top_scorer_fetch_and_cache(tmp_path, monkeypatch):
    db = hf.connect(str(tmp_path / "f.db"))
    calls = []

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        calls.append(url)
        # NHL отдаёт 403 на дефолтный UA urllib — требуем браузерный
        assert any(str(v).startswith("Mozilla") for v in req.headers.values())
        return _Resp(json.dumps({"skaters": [
            {"skaterFullName": "A", "goals": 10},
            {"skaterFullName": "David Pastrnak", "goals": 25}]}).encode())

    monkeypatch.setattr(hf.urllib.request, "urlopen", fake_urlopen)
    assert hf.top_scorer(db, "Boston Bruins", "BOS", now=NOW) == "David Pastrnak"
    assert len(calls) == 1 and "club-stats/BOS/20262027" in calls[0]
    # второй раз — из кэша, без запроса
    assert hf.top_scorer(db, "Boston Bruins", "BOS", now=NOW) == "David Pastrnak"
    assert len(calls) == 1


def test_goalie_and_b2b_stack(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_HOCKEY_FACTORS", "1")
    db = hf.connect(str(tmp_path / "f.db"))
    gl = (Goalie("Stuart Skinner", "projected", None, None),
          Goalie("Joseph Woll", "confirmed", None, None))
    v = _view(goalies=gl, b2b=(True, False))
    f = hf.apply(v, db=db, now=NOW)
    assert f["mult"]["home"] == pytest.approx(0.94 * 0.96)
    assert f["mult"]["away"] == 1.0 and f["skip"] is False
    assert any("PROJECTED" in w for w in v.warnings) and any("b2b" in w for w in v.warnings)
    p = 0.60 * 0.94 * 0.96
    assert v.model["ml_home"] == pytest.approx(p / (p + 0.40))
    # confirmed + отдых → ничего не меняется
    v2 = _view(goalies=(Goalie("S", "confirmed", None, None),
                        Goalie("W", "confirmed", None, None)))
    f2 = hf.apply(v2, db=db, now=NOW)
    assert f2["mult"] == {"home": 1.0, "away": 1.0} and v2.model["ml_home"] == 0.60


def test_factors_disabled_and_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FOOTY_HOCKEY_FACTORS", "0")
    db = hf.connect(str(tmp_path / "f.db"))
    hf.add_injury(db, "Boston Bruins", "X", star=True, now=NOW)
    v = _view()
    assert hf.apply(v, db=db, now=NOW) is None and v.model["ml_home"] == 0.60
    path = str(tmp_path / "f.db")
    rc = cli.main(["nhl-injury", "add", "--team", "Toronto Maple Leafs",
                   "--player", "Auston Matthews", "--star", "--db", path])
    assert rc == 0 and "Matthews" in capsys.readouterr().out
    rc = cli.main(["nhl-injury", "list", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "Matthews" in out and "⭐" in out
    rc = cli.main(["nhl-injury", "rm", "--team", "Toronto Maple Leafs",
                   "--player", "Auston Matthews", "--db", path])
    assert rc == 0
    assert cli.main(["nhl-injury", "list", "--db", path]) == 0
    out = capsys.readouterr().out
    assert "Matthews" not in out and "Boston Bruins: X" in out
