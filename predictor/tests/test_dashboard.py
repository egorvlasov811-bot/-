from footy import dashboard


def test_collect_returns_all_blocks(tmp_path):
    d = dashboard.collect(str(tmp_path / "empty.db"))
    for key in ("football", "nhl", "nba", "vbank", "picks", "lab", "blocked",
                "roles", "calibration"):
        assert key in d, key
    assert d["vbank"]["bank"] == d["vbank"]["start"] == 5000.0
    assert d["vbank"]["target"] == 100000.0
    assert d["vbank"]["progress"] == 0.05
    # пустые журналы — без ошибок, просто нули
    assert d["nba"]["matches"] == 0 and d["nhl"]["matches"] == 0
    # роли читаются из конфига даже без базы
    assert d["roles"]["golden"] and d["roles"]["anti"]
    nba_golden = [r for r in d["roles"]["golden"] if r["sport"] == "nba"]
    assert any(r["n"] and r["n"] >= 50 for r in nba_golden)


def test_collect_real_db_shape():
    d = dashboard.collect()
    assert set(("football", "nhl", "nba", "vbank", "picks")) <= set(d)
    assert isinstance(d["picks"], dict)
