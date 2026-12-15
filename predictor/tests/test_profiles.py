from types import SimpleNamespace

from footy import profiles


def _g(h, a, start, hg, ag):
    return SimpleNamespace(home=h, away=a, start=start, hg=hg, ag=ag)


GAMES = [
    _g("Alpha", "Beta", "2026-11-01T00:00:00Z", 2, 1),
    _g("Gamma", "Alpha", "2026-11-03T00:00:00Z", 0, 3),
    _g("Alpha", "Beta", "2026-11-06T00:00:00Z", 1, 1),
    _g("Alpha", "Gamma", "2026-11-09T00:00:00Z", 4, 2),
    _g("Beta", "Gamma", "2026-11-10T00:00:00Z", 1, 0),
    _g("Alpha", "Beta", "2026-12-12T00:00:00Z", 5, 1),
    _g("Gamma", "Alpha", "2026-12-13T00:00:00Z", 2, 5),
]


def test_season_and_trend_split():
    p = profiles.team_profile(GAMES, "Alpha", "2026-12-15T00:00:00Z")
    assert p["n"] == 6
    s = p["season"]
    assert s["n"] == 6 and abs(s["gf"] - 20 / 6) < 1e-9      # (2+3+1+4+5+5)/6
    t = p["trend"]                                          # тренд(7) = вся история
    assert t["n"] == 6 and abs(t["delta_gf"]) < 1e-9
    # тренд из последних 2: голы 5.0 против сезона 3.33
    p2 = profiles.team_profile(GAMES, "Alpha", "2026-12-15T00:00:00Z", trend_n=2)
    assert p2["trend"]["n"] == 2 and abs(p2["trend"]["delta_gf"] - (5.0 - 20 / 6)) < 1e-9
    assert profiles.team_profile(GAMES, "Delta", "2026-12-15T00:00:00Z") is None


def test_win_pct_nba_mode():
    p = profiles.team_profile(GAMES, "Beta", "2026-12-15T00:00:00Z",
                              win_pts=1, draw_pts=0)
    assert abs(p["season"]["pts_pct"] - 0.25) < 1e-9        # 1 победа из 4 (ничья=0)


def test_profile_lines_format():
    lines = profiles.profile_lines(GAMES, "Alpha", "Gamma", "2026-12-15T00:00:00Z")
    assert len(lines) == 2
    assert lines[0].startswith("📊 сезон:") and "📈" not in lines[0]
    assert lines[1].startswith("📈 тренд(")
    assert profiles._short("Oklahoma City Thunder") == "Thunder"
