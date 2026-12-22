"""Shadow-фичи nhl_team_form: сбор из моков NHL Stats/MoneyPuck и показ в
карточке preliminary. Главное: EV/вероятность НЕ меняются от наличия фич.
Офлайн: NhlData/MoneyPuck подменены моками (гард conftest)."""
from datetime import datetime, timezone

import pytest

from footy import preliminary_picks as pp, team_form
from footy.data.nhl import NhlGame, NHL_TEAMS

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
START = "2026-12-18T00:30:00Z"
HOME, AWAY = "New Jersey Devils", "Toronto Maple Leafs"


_REV = {n: a for a, n in NHL_TEAMS.items()}


def _g(i, day, home, away, hs, as_, hg, ag):
    return NhlGame(id=i, date=day, start=f"{day}T00:00:00Z", home=home, away=away,
                   home_abbr=_REV.get(home, "NJD"), away_abbr=_REV.get(away, "TOR"),
                   state="OFF", hg=hg, ag=ag,
                   home_sog=hs, away_sog=as_, last_period="REG")


class _FakeNhl:
    def __init__(self, games):
        self.games = games

    def range(self, d0, d1):
        return list(self.games)


class _FakePuck:
    def goalie(self, name):
        return {"gsax60": 0.35} if name == "Goalie H" else None

    def season(self, season):
        return {"connor hellebuyck": {"name": "Connor Hellebuyck", "team": "NJD", "gp": 18},
                "jake allen": {"name": "Jake Allen", "team": "NJD", "gp": 13},
                "calvin pickard": {"name": "Calvin Pickard", "team": "NJD", "gp": 2},
                "sergei bobrovsky": {"name": "Sergei Bobrovsky", "team": "TOR", "gp": 20},
                "anthony stolarz": {"name": "Anthony Stolarz", "team": "TOR", "gp": 17}}


def _games():
    return [
        _g(1, "2026-12-10", HOME, "X", 30, 20, 3, 1),
        _g(2, "2026-12-11", HOME, "X", 28, 22, 2, 2),
        _g(3, "2026-12-12", HOME, "X", 32, 24, 4, 2),
        _g(4, "2026-12-13", HOME, "X", 26, 26, 1, 3),
        _g(5, "2026-12-14", HOME, "X", 30, 20, 3, 1),
        _g(6, "2026-12-17", HOME, "X", 34, 18, 5, 0),   # вчера → B2B
        _g(7, "2026-12-16", AWAY, "X", 25, 25, 2, 2),
    ]


def _db(tmp_path):
    from footy import hockey_journal as hj
    db = hj.connect(str(tmp_path / "tf.db"))
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, ?, ?, ?)", (NOW.isoformat(), HOME, AWAY, START))
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'ml', 'home', '', .70, 1.5, 1.5)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, point, price, prob, model, ev, confidence) VALUES (1, 7, 'Победа NJD', 'ml', 'home', '', "
               "1.5, .70, .72, .08, '')")
    db.commit()
    return db


def test_fill_from_mocked_sources(tmp_path):
    db = _db(tmp_path)
    n = team_form.fill(db, [{"home": HOME, "away": AWAY, "start": START,
                             "g_home": "Goalie H", "g_away": "Goalie A"}],
                       now=NOW, nhl=_FakeNhl(_games()), moneypuck=_FakePuck())
    assert n == 2
    h = team_form.latest(db, HOME, NOW)
    assert h["shots_for"] == 30.0                     # 180 бросков / 6 матчей
    assert abs(h["pdo"] - (18 / 180 + 121 / 130)) < 1e-9
    assert h["last5_shots"] == 30.0                   # 150 / 5
    assert abs(h["last10_pdo"] - h["pdo"]) < 1e-9     # окно 10 >= 6 матчей
    assert h["b2b_flag"] == 1 and h["travel_km"] == 0.0 and h["xg"] is None
    assert h["gsax60"] == 0.35 and h["goalie"] == "Goalie H"
    a = team_form.latest(db, AWAY, NOW)
    assert a["shots_for"] == 25.0 and a["b2b_flag"] == 0 and a["gsax60"] is None


def test_features_shown_and_ev_unchanged(tmp_path):
    db = _db(tmp_path)
    before = pp.collect_picks(db, now=NOW)
    assert before[0]["features"]["pdo"] is None       # до сбора — «нет данных»
    team_form.fill(db, [{"home": HOME, "away": AWAY, "start": START,
                         "g_home": "Goalie H", "g_away": "Goalie A",
                         "confirmed": 1}],   # вратарь confirmed: гейт −10% не активен
                   now=NOW, nhl=_FakeNhl(_games()), moneypuck=_FakePuck())
    after = pp.collect_picks(db, now=NOW)
    # защита от включения shadow-фич в расчёт: p/EV/стейк не изменились
    assert after[0]["ev"] == before[0]["ev"] == 0.72 * 1.5 - 1
    assert after[0]["prob"] == before[0]["prob"] == 0.72
    assert after[0]["prob_adj"] == before[0]["prob_adj"]
    f = after[0]["features"]
    assert abs(f["pdo"]["home"]["season"] - (18 / 180 + 121 / 130)) < 1e-9
    assert f["pdo"]["home"]["last10"] is not None
    assert f["shots"]["home"]["season"] == 30.0 and f["shots"]["home"]["last5"] == 30.0
    assert f["shots"]["away"]["season"] == 25.0
    assert f["gsax"]["home"]["gsax60"] == 0.35 and f["gsax"]["away"] is None
    assert f["travel"]["home"]["km"] == 0.0           # предыдущий матч дома
    assert abs(f["travel"]["away"]["km"] - 537.9) < 0.05   # TOR → Newark
    text = pp.render(after)
    assert "сезон 1.031 → последние 10" in text
    assert "сезон 30.0/матч, последние 5 30.0" in text
    assert "GSAx/60 +0.35" in text
    assert "Перелёты: NJD: 0 км" in text and "Судьи: нет данных" in text


def test_travel_haversine_and_null(tmp_path):
    """travel_km = haversine(город предыдущего матча, город текущего);
    нет предыдущего матча → NULL. 0 внешних запросов."""
    from footy.team_form import CITY_COORDS, haversine_km
    assert abs(haversine_km(CITY_COORDS["NJD"], CITY_COORDS["TOR"]) - 537.9) < 0.05
    db = _db(tmp_path)
    games = [g for g in _games() if g.id != 6]
    games.append(_g(8, "2026-12-17", AWAY, HOME, 25, 25, 2, 2))  # вчера в TOR
    team_form.fill(db, [{"home": HOME, "away": AWAY, "start": START}], now=NOW,
                   nhl=_FakeNhl(games), moneypuck=_FakePuck())
    h = team_form.latest(db, HOME, NOW)
    assert abs(h["travel_km"] - 537.9) < 0.05         # Toronto → Newark
    # команда без сыгранных матчей в окне → NULL (начало сезона)
    team_form.fill(db, [{"home": "Boston Bruins", "away": AWAY, "start": START}],
                   now=NOW, nhl=_FakeNhl(games), moneypuck=_FakePuck())
    assert team_form.latest(db, "Boston Bruins", NOW)["travel_km"] is None


def _fill(db, **over):
    entry = {"home": HOME, "away": AWAY, "start": START,
             "g_home": "Jake Allen", "g_away": "Anthony Stolarz", "confirmed": 0}
    entry.update(over)
    team_form.fill(db, [entry], now=NOW, nhl=_FakeNhl(_games()), moneypuck=_FakePuck())
    return pp.collect_picks(db, now=NOW)[0]


def test_goalie_disagree_top2_denoise(tmp_path):
    """Топ-2 по gp: platoon/backup → None; не в топ-2 / имя не матчится
    (fail-open) / gp<5 → бейдж-аномалия; confirmed=1 → None всегда."""
    db = _db(tmp_path)
    # DF=Allen в топ-2 NJD (Hellebuyck 18, Allen 13), но не лидер → None;
    # DF=Stolarz в топ-2 TOR (Bobrovsky 20, Stolarz 17) → None
    p = _fill(db)
    assert p["features"]["goalie_disagree"] is None
    # вратарь не confirmed → confidence ×0.9 (гейт 22.12), EV следует за prob
    assert p["ev"] == pytest.approx(0.72 * 0.9 * 1.5 - 1)
    assert "⚠️" not in pp.render([p]) and "⏳" not in pp.render([p])
    # DF=роук из AHL, имени нет в MP команды → fail-open, бейдж-аномалия
    p = _fill(db, g_home="AHL Rookie")
    gd = p["features"]["goalie_disagree"]["home"]
    assert gd == ("⚠️ DF ставит AHL Rookie — его нет в топ-2 по gp у MP "
                  "(проверь: вызов/трейд/травма)")
    assert p["ev"] == pytest.approx(0.72 * 0.9 * 1.5 - 1)
    assert "⚠️ NJD: DF ставит AHL Rookie" in pp.render([p])
    # DF=Pickard с gp=2 (<5) — не «реальный» кандидат топ-2 → бейдж
    p = _fill(db, g_home="Calvin Pickard")
    assert p["features"]["goalie_disagree"]["home"].startswith("⚠️ DF ставит Calvin Pickard")
    # confirmed=1 → None независимо от расхождения
    p = _fill(db, g_home="AHL Rookie", confirmed=1)
    assert p["features"]["goalie_disagree"] is None
    assert "⚠️" not in pp.render([p])
    # совпадение с лидером → None
    p = _fill(db, g_home="Connor Hellebuyck")
    assert p["features"]["goalie_disagree"] is None


def test_default_sources_crosscheck(tmp_path, monkeypatch):
    """Сверка работает и когда источники не переданы явно (дефолт fill):
    регрессия на порядок инициализации moneypuck/mp_season."""
    import footy.data.moneypuck as mp_mod
    import footy.data.nhl as nhl_mod
    monkeypatch.setenv("FOOTY_MONEYPUCK", "1")
    monkeypatch.setattr(nhl_mod, "NhlData", lambda *a, **k: _FakeNhl(_games()))
    monkeypatch.setattr(mp_mod, "MoneyPuck", lambda *a, **k: _FakePuck())
    db = _db(tmp_path)
    team_form.fill(db, [{"home": HOME, "away": AWAY, "start": START,
                         "g_home": "AHL Rookie", "g_away": "Anthony Stolarz"}], now=NOW)
    row = team_form.latest(db, HOME, NOW)
    assert row["mp_goalie"] == "Connor Hellebuyck"
    assert row["goalie_disagree"] == ("⚠️ DF ставит AHL Rookie — его нет в топ-2 по gp "
                                     "у MP (проверь: вызов/трейд/травма)")


def test_snapshot_hook_fills_form(tmp_path, monkeypatch):
    """snapshot_all дозаполняет nhl_team_form; сбой сбора не ломает снимок."""
    from footy import hockey_journal as hj

    class _Svc:
        def upcoming(self, days=2):
            return [_g(7, "2026-12-18", HOME, AWAY, None, None, None, None)]

        def analyze(self, g):
            class V:
                game = g
                model = {"ml_home": 0.7}
                line = {"ml": {"home": 1.5}}
                bets = []
                picks = []
                goalies = None
            return V()

    db = hj.connect(str(tmp_path / "hook.db"))
    calls = []
    monkeypatch.setattr(team_form, "fill",
                        lambda db, entries, now=None, **kw: calls.append(entries) or 0)
    assert hj.snapshot_all(_Svc(), db, now=NOW) == 1
    assert calls and calls[0][0]["home"] == HOME and calls[0][0]["start"] == _g(
        7, "2026-12-18", HOME, AWAY, None, None, None, None).start
    # сбой сбора shadow-фич не ломает снимок
    monkeypatch.setattr(team_form, "fill",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert hj.snapshot_all(_Svc(), db, now=NOW) == 1
