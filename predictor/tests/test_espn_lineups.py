from footy.data.espn_lineups import EspnLineups


def roster(team_id, name, starters, ga=None):
    ga = ga or {}
    return {"team": {"id": team_id, "displayName": name},
            "roster": [{"starter": True, "athlete": {"displayName": p},
                        "stats": [{"name": "totalGoals", "displayValue": str(ga.get(p, 0))},
                                  {"name": "goalAssists", "displayValue": "0"}]} for p in starters]}


SURN = ["Aaltonen", "Bakker", "Coelho", "Dijkstra", "Eriksen", "Fofana", "Gomes", "Haaland", "Ivanov", "Jansen", "Kovac"]
XI = [f"Jan {n}" for n in SURN]


def fake_get(url, params):
    if url.endswith("scoreboard"):
        if "ned.1" in url:
            return {"events": [{"id": "100", "date": "2026-10-25T14:00Z", "competitions": [{"competitors": [
                {"homeAway": "home", "team": {"id": "1", "displayName": "Fortuna Sittard"}},
                {"homeAway": "away", "team": {"id": "2", "displayName": "Excelsior"}}]}]}]}
        return {"events": []}
    eid = params["event"]
    if eid == "100":
        last5 = [{"team": {"id": "1"}, "events": [{"id": f"h{i}"} for i in range(5)]},
                 {"team": {"id": "2"}, "events": [{"id": f"a{i}"} for i in range(5)]}]
        home_today = XI[3:] + ["Tim Lopez", "Rui Moreno", "Ole Nygaard"]          # трое из основы не в старте
        return {"rosters": [roster("1", "Fortuna Sittard", home_today),
                            roster("2", "Excelsior", XI)], "lastFiveGames": last5}
    team = "1" if eid.startswith("h") else "2"
    return {"rosters": [roster(team, "T", XI, {XI[0]: 1, XI[1]: 1})]}


def test_espn_lineup_and_regulars(tmp_path):
    src = EspnLineups(directory=str(tmp_path), get=fake_get, leagues=("ned.1", "eng.2"))
    lu = src.for_match("Fortuna Sittard", "Excelsior", "2026-10-25T14:00:00Z")
    assert lu["home"].known and [m.name for m in lu["home"].missing] == XI[:3]
    assert lu["home"].rotation                                      # 3 основных — ротация
    assert lu["away"].known and lu["away"].missing == []
    assert src.for_match("Ajax", "PSV", "2026-10-25T14:00:00Z") is None


def test_merge_sources():
    from footy.data.lineups import Regular, SideLineup, merge_regulars, merge_side
    u = [Regular("Khvicha Kvaratskhelia", 900, 0.3), Regular("Stanislav Lobotka", 900, 0.05),
         Regular("Mathias Olivera", 900, 0.02)]                      # Оливера — только Understat, мал
    e = [Regular("Khvicha Kvaratskhelia", 450, 0.4), Regular("Stanislav Lobotka", 450, 0.1),
         Regular("Scott McTominay", 450, 0.3)]                       # МакТоминей — только ESPN, заметен
    regs = merge_regulars(u, e)
    assert [r.name for r in regs] == ["Khvicha Kvaratskhelia", "Stanislav Lobotka", "Scott McTominay"]
    api = SideLineup("Napoli", ["K. Kvaratskhelia", "S. Lobotka", "A. Rrahmani"])
    esp = SideLineup("Napoli", ["Khvicha Kvaratskhelia", "Stanislav Lobotka", "Amir Rrahmani",
                                "Scott McTominay"])
    m = merge_side(api, esp, regs)
    assert m.sources == ["API-Football", "ESPN"] and m.missing == []   # МакТоминей есть в ESPN XI
    assert m.notes and "только ESPN — Scott McTominay" in m.notes[0]
    only = merge_side(api, None, regs)
    assert [r.name for r in only.missing] == ["Scott McTominay"]
