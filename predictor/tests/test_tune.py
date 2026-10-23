import json

from footy import tune


def test_params_used_only_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_LEAGUE_PARAMS", "1")
    path = str(tmp_path / "p.json")
    json.dump({"D1": {"best": [730.0, 10.0, -0.12], "use": True},
               "E0": {"best": [540.0, 5.0, -0.12], "use": False}}, open(path, "w"))
    tune._load.cache_clear()
    assert tune.params("BL1", path) == (730.0, 10.0, -0.12)
    assert tune.params("PL", path) == tune.DEFAULT
    monkeypatch.setenv("FOOTY_LEAGUE_PARAMS", "")
    assert tune.params("BL1", path) == tune.DEFAULT
    tune._load.cache_clear()
