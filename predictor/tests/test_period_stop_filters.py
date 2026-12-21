"""Стоп-фильтры периодных ног (спека 21.12): check_period_stop_filters по
лайв-состоянию (period, hg, ag, is_home_favorite); аудит на наших данных
n<30 → гейт ВЫКЛЮЧЕН (только ⛔-пометка в payload); основные рынки не
трогаются. Тесты спеки: P3 ведёт 1-0 → False, P2 ведёт 2-0 → False,
P1 0-0 → True."""
from datetime import datetime, timezone

from footy import period_stops as ps, preliminary_picks as pp

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def _pick(market="team_totals_p3", side="team1_over", point="0.5"):
    return {"market": market, "side": side, "point": point}


def test_p3_home_favorite_leads_one_stop():
    assert ps.check_period_stop_filters(_pick(), (3, 1, 0, True)) is False
    assert ps.period_stop_reason(_pick(), (3, 1, 0, True)) == ps.P3_REASON


def test_p2_favorite_leads_two_stop():
    assert ps.check_period_stop_filters(
        _pick("team_totals_p2", "team1_over"), (2, 2, 0, True)) is False
    # гостевой фаворит ведёт 2+ — зеркально
    assert ps.check_period_stop_filters(
        _pick("team_totals_p2", "team2_over"), (2, 0, 2, False)) is False


def test_p1_zero_zero_passes():
    assert ps.check_period_stop_filters(
        _pick("team_totals_p1", "team1_over"), (1, 0, 0, True)) is True
    assert ps.check_period_stop_filters(_pick(), None) is True


def test_main_markets_untouched():
    for market, side, point in (("regsp", "home", "0"), ("regtot", "over", "5.5"),
                                ("ml", "home", ""), ("team", "home_over", "2.5")):
        for state in ((3, 1, 0, True), (2, 2, 0, True), (2, 0, 2, False)):
            assert ps.check_period_stop_filters(
                {"market": market, "side": side, "point": point}, state) is True


def test_non_itb05_and_other_period_pass():
    assert ps.check_period_stop_filters(
        _pick(point="1.5"), (3, 1, 0, True)) is True
    assert ps.check_period_stop_filters(
        _pick("ptot", "1_over"), (3, 1, 0, True)) is True
    assert ps.check_period_stop_filters(_pick(), (3, 2, 0, True)) is True


def test_audit_small_n_gate_off(tmp_path):
    import sqlite3
    from footy import advice_journal as aj, hockey_journal as hj
    db = aj.connect(str(tmp_path / "ps.db"))
    db.executescript(hj.SCHEMA)
    for i in range(7):
        db.execute("INSERT INTO nhl_snapshots (taken_at, game_id, home, away, start, "
                   "f_home) VALUES (?,?,?,?,?,?)",
                   (NOW.isoformat(), i, f"H{i}", f"A{i}",
                    "2026-12-20T20:00:00Z", 0.6))
        db.execute("INSERT INTO nhl_results (game_id, hg, ag, last_period, "
                   "hp1, ap1, hp2, ap2, hp3, ap3) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (i, 3, 2, "REG", 1, 0, 1, 1, 1 if i < 3 else 0, 1))
    db.commit()
    audit = ps.audit_period_stops(db)
    assert audit["p3_home_lead1"]["n"] == 7
    assert audit["p3_home_lead1"]["won"] == 3
    assert ps.gate_enabled(audit) is False          # n<30 → не внедрять
    assert ps.gate_enabled({"x": {"n": 30, "won": 14, "winrate": 14 / 30}}) is True
    assert ps.gate_enabled({"x": {"n": 30, "won": 20, "winrate": 20 / 30}}) is False
    db.close()


def test_payload_mark_and_render_badge(tmp_path):
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    legs = pp.collect_picks(db, now=PNOW)
    assert legs and all(p["period_stop_reason"] is None for p in legs)  # прематч
    legs[0]["period_stop_reason"] = ps.P3_REASON
    assert "⛔ стоп-фильтр: " + ps.P3_REASON in pp.render(legs)
    db.close()
