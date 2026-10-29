from datetime import datetime, timezone

from footy import motivation as mv, picks


class FakeEspn:
    def find(self, home, away, kickoff):
        return {"league": "ita.1", "id": "1", "home_id": "10", "away_id": "20"}

    def _summary(self, lg, eid, final):
        return {"last5": [
            {"team": {"id": "10"}, "events": [{"gameDate": "2026-10-26T19:00Z",
                                               "competitionName": "UEFA Champions League"}]},
            {"team": {"id": "20"}, "events": [{"gameDate": "2026-10-22T19:00Z",
                                               "competitionName": "Serie A"}]}]}

    def _day(self, lg, day):
        if lg == "uefa.champions" and day == "2026-11-01":
            return [{"home": "Inter Milan", "away": "Arsenal", "home_id": "10", "away_id": "30"},
                    {"home": "Real Madrid", "away": "Genoa B", "home_id": "40", "away_id": "41"}]
        return []


def test_flags(monkeypatch):
    monkeypatch.setenv("FOOTY_MOTIVATION", "1")
    mv._cache.clear()
    d = {"home": "Inter Milan", "away": "Genoa", "kickoff": "2026-10-29T19:45:00Z",
         "1x2": {"home": 0.7, "draw": 0.18, "away": 0.12}}
    fl = mv.flags(d, espn=FakeEspn())
    codes = {(f["code"], f["side"]) for f in fl}
    assert ("short_rest", "home") in codes          # 3 дня против 7
    assert ("euro_next", "home") in codes           # ЛЧ через 3 дня
    euro = next(f for f in fl if f["code"] == "euro_next")
    assert "беречь основу" in euro["text"]           # фаворит
    assert mv.lines(fl)[0].startswith("🧠")
    db = picks.connect(":memory:")
    mv.record(db, d, fl)
    assert db.execute("SELECT count(*) FROM motivation_flags").fetchone()[0] == 2


def test_off_by_default_in_tests():
    assert mv.flags({"home": "A", "away": "B", "kickoff": "2026-10-29T19:45:00Z"}) == []


def test_hockey_params_match_history():
    # ничьи в осн. время и пустые ворота: модель против факта 4124 матчей НХЛ
    from collections import Counter
    from footy import hockey as hk

    class M(hk.HockeyModel):
        def __init__(self):
            self.p = hk.HockeyParams()
    m = M().matrix(3.09, 2.88)
    c = Counter()
    for i in range(len(m)):
        for j in range(len(m)):
            c[min(abs(i - j), 4)] += m[i][j]
    fact = {0: 0.221, 1: 0.177, 2: 0.198, 3: 0.236}
    assert all(abs(c[k] - v) < 0.03 for k, v in fact.items())


class LegEspn(FakeEspn):
    def _summary(self, lg, eid, final):
        return {"last5": []}

    def _day(self, lg, day):
        if lg != "uefa.champions":
            return []
        if day == "2027-03-11":
            return [{"id": "1", "home_id": "10", "away_id": "20", "leg": 2, "final": False}]
        if day == "2027-03-04":     # первая игра: гости ответной (20) дома выиграли 2:0
            return [{"id": "0", "home_id": "20", "away_id": "10", "leg": 1, "final": True,
                     "hs": "2", "as": "0"}]
        return []

    def find(self, home, away, kickoff):
        return {"league": "uefa.champions", "id": "1", "home_id": "10", "away_id": "20"}


def test_second_leg_aggregate(monkeypatch):
    monkeypatch.setenv("FOOTY_MOTIVATION", "1")
    mv._cache.clear()
    fl = mv.flags({"home": "Inter Milan", "away": "Genoa", "kickoff": "2027-03-11T20:00:00Z"},
                  espn=LegEspn())
    leg = next(f for f in fl if f["code"].startswith("leg2"))
    assert leg["code"] == "leg2_lead" and leg["side"] == "away" and "+2" in leg["text"]


class TableEspn(FakeEspn):
    def find(self, home, away, kickoff):
        return {"league": "ita.1", "id": "1", "home_id": "10", "away_id": "20"}

    def _summary(self, lg, eid, final):
        return {"last5": []}

    def _day(self, lg, day):
        return []

    def get(self, url, params):
        rows = [{"team": {"id": str(i)}, "stats": [{"name": "points", "value": 80 - 4 * i},
                                                  {"name": "gamesPlayed", "value": 34}]}
                for i in range(20)]
        rows[10]["team"]["id"] = "10"      # середина таблицы: 40 очков, 4 тура до конца
        return {"children": [{"standings": {"entries": rows}}]}

    def _cached(self, name, ttl, fetch):
        return fetch()


def test_nothing_to_play(monkeypatch):
    monkeypatch.setenv("FOOTY_MOTIVATION", "1")
    mv._cache.clear()
    fl = mv.flags({"home": "A", "away": "B", "kickoff": "2027-05-10T18:00:00Z"}, espn=TableEspn())
    assert any(f["code"] == "nothing_to_play" and f["side"] == "home" for f in fl)
