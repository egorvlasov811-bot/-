from datetime import datetime, timezone

from footy import lineup_watch, picks
from footy.data.lineups import Regular, SideLineup


def _db(tmp_path):
    return picks.connect(str(tmp_path / "l.db"))


def test_limit_counts_today_coupons(tmp_path):
    db = _db(tmp_path)
    assert picks.day_risk(db)["limit"] is None
    assert "/limit 1000" in picks.limit_text(picks.day_risk(db))
    picks.set_limit(db, 1000)
    picks.record_user(db, "Арсенал - Челси: П1 2.0\nсумма 400\nпроиграл")
    picks.record_user(db, "Бавария - Байер: ТБ 2.5 1.5\nсумма 300")
    r = picks.day_risk(db)
    assert (r["staked"], r["returned"], r["pending"], r["risk"]) == (700, 0, 300, 700)
    assert "До лимита дня 300₽ из 1000₽" in picks.limit_text(r)
    picks.record_user(db, "Интер - Милан: X 3.4\nсумма 300")
    assert "исчерпан" in picks.limit_text(picks.day_risk(db))
    picks.set_limit(db, None)
    assert picks.get_limit(db) is None


class Src:
    def __init__(self, lu):
        self.lu, self.calls = lu, 0

    def for_match(self, home, away, kickoff):
        self.calls += 1
        return self.lu


NOW = datetime(2026, 10, 25, 14, 0, tzinfo=timezone.utc)


class RB:
    def __init__(self, fb=(), nhl=()):
        self.fb, self.nhl = list(fb), list(nhl)

    def events(self, book):
        return self.fb

    def us_events(self, book, sport):
        return self.nhl if sport == "hockey" else []


def test_lineup_alert_once_with_verdicts(tmp_path):
    from footy.data.rubk import RuEvent
    db = _db(tmp_path)
    picks.add_pick(db, source="footy", home="Arsenal", away="Chelsea", prob=0.36,
                   kickoff="2026-10-25T15:00:00+00:00", bet="П2", price=3.1, status="VALUE")
    picks.add_pick(db, source="paper", home="Arsenal", away="Chelsea",
                   kickoff="2026-10-25T15:00:00+00:00", bet="ТБ 2.5", status="TOP")
    picks.record_user(db, "25.10\nАрсенал - Челси: ТБ 2.5 1.8\nсумма 200")
    # далёкий матч — рано
    picks.add_pick(db, source="footy", home="Inter", away="Milan",
                   kickoff="2026-10-25T19:45:00+00:00", bet="П1", status="VALUE")
    away = SideLineup("Chelsea", ["A"], known=True,
                      missing=[Regular("Cole Palmer", 900, 0.35)])
    home = SideLineup("Arsenal", ["B"], known=True)
    src = Src({"home": home, "away": away})
    rb = RB(fb=[RuEvent("Арсенал", "Челси", datetime(2026, 10, 25, 15, tzinfo=timezone.utc), "АПЛ",
                        {"1x2": {"home": 1.9, "draw": 3.6, "away": 2.9},
                         "totals": {"2.5": {"over": 1.85, "under": 1.95}}})])
    out = []
    assert lineup_watch.run(db, lambda c, t: out.append(t), [1], src, NOW, rubooks=rb) == 1
    text = out[0]
    assert "Составы вышли" in text and "Cole Palmer (35% атаки)" in text and "ротация" in text
    assert "бот: <b>П2</b> — ⚠️ против ставки" in text
    assert "Пари 2.90 (было 3.10) · шанс 36% · +4.4% → ✅ ставь" in text
    assert "твоя: <b>ТБ 2.5</b> — ⚠️ голов может быть меньше" in text
    assert lineup_watch.run(db, lambda c, t: out.append(t), [1], src, NOW, rubooks=rb) == 0
    assert len(out) == 1 and src.calls == 1


class GK:
    def __init__(self, confirmed):
        from footy.data.goalies import Goalie
        g = lambda n: Goalie(name=n, status="confirmed" if confirmed else "projected",
                             sv=0.9, gaa=2.5, games=5)
        self.pair = (g("Juuse Saros"), g("Mackenzie Blackwood"))

    def day(self, d):
        return {("Nashville Predators", "Colorado Avalanche"): self.pair}


def test_hockey_waits_for_goalies_then_last_call(tmp_path):
    from footy.data.rubk import RuEvent
    db = _db(tmp_path)
    ko = "2026-10-26T00:00:00+00:00"
    picks.add_pick(db, source="footy", sport="hockey", home="Нэшвилл", away="Колорадо", prob=0.49,
                   kickoff=ko, bet="Фора Колорадо -1.5 (осн. время)", price=2.05, status="VALUE")
    rb = RB(nhl=[RuEvent("Нэшвилл", "Колорадо", datetime(2026, 10, 26, tzinfo=timezone.utc), "НХЛ",
                         {"ml": {"home": 2.6, "away": 1.5},
                          "reg": {"spreads": {"home": {"1.5": 1.7}, "away": {"-1.5": 1.95}}}})])
    out = []
    t60 = datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc)
    assert lineup_watch.run(db, lambda c, t: out.append(t), [1], now=t60, rubooks=rb,
                            goalies_src=GK(False)) == 0            # ждём вратарей
    t30 = datetime(2026, 10, 25, 23, 30, tzinfo=timezone.utc)
    assert lineup_watch.run(db, lambda c, t: out.append(t), [1], now=t30, rubooks=rb,
                            goalies_src=GK(False)) == 1            # последний звонок
    assert "не все подтверждены" in out[0]
    assert "Пари 1.95 (было 2.05) · шанс 49% · -4.4% → ❌ не ставь — нужно от 2.00" in out[0]


def test_hockey_sends_when_goalies_confirmed(tmp_path):
    db = _db(tmp_path)
    picks.add_pick(db, source="footy", sport="hockey", home="Нэшвилл", away="Колорадо", prob=0.49,
                   kickoff="2026-10-26T00:00:00+00:00", bet="Фора Колорадо -1.5 (осн. время)",
                   price=2.05, status="VALUE")
    out = []
    t60 = datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc)
    assert lineup_watch.run(db, lambda c, t: out.append(t), [1], now=t60, rubooks=RB(),
                            goalies_src=GK(True)) == 1
    assert "Вратари подтверждены" in out[0] and "Juuse Saros ✅" in out[0]


def test_bet_side():
    assert lineup_watch.bet_side("П1") == "home"
    assert lineup_watch.bet_side("ИТБ2 1.5") == "away"
    assert lineup_watch.bet_side("ТМ 2.5") is None
    assert lineup_watch.bet_side("Ж/К ТБ 3.5") is None


def test_verdict_only_by_user_books():
    from footy import cards
    only_mar = {"ru": {"marathon": 2.1}}
    assert cards._ru_best(only_mar) is None
    assert "в Пари такой линии нет" in cards._ru_line(only_mar, 1.9)
    both = {"ru": {"pari": 1.8, "fonbet": 1.8, "marathon": 1.95}}
    assert cards._ru_best(both) == ("pari", 1.8)
    line = cards._ru_line(both, 1.9)
    assert line.startswith("Пари/Фонбет 1.8 ") and "✅" not in line and "Марафон 1.95 (для сравнения)" in line


def test_ru_advice_merges_with_bot_match(tmp_path):
    db = _db(tmp_path)
    ko = "2026-10-25T15:00:00+00:00"
    picks.add_pick(db, source="paper", home="Crystal Palace FC", away="Newcastle United FC",
                   kickoff=ko, bet="П2", status="TOP")
    picks.add_pick(db, source="footy", home="Кристал Пэлас", away="Ньюкасл", kickoff=ko,
                   bet="ТБ 1.5", prob=0.84, price=1.18, status="PLAY")
    ms = lineup_watch.due_matches(db, NOW)
    assert len(ms) == 1 and ms[0]["home"] == "Crystal Palace FC" and len(ms[0]["legs"]) == 1


def test_price_now_translates_team_names():
    ev = {"sport": "hockey", "home": "Нэшвилл", "away": "Колорадо",
          "odds": {"reg": {"spreads": {"home": {"1.5": 1.7}, "away": {"-1.5": 1.95}}}}}
    assert lineup_watch.price_now(ev, "Фора Colorado Avalanche -1.5 (осн. время)",
                                  "Nashville Predators", "Colorado Avalanche") == 1.95


def test_day_text_shows_prob():
    from footy import picks
    db = picks.connect(":memory:")
    db.execute("INSERT INTO picks (source, kickoff, home, away, bet, prob, price, status, result) "
               "VALUES ('footy','2026-10-26T18:00:00Z','Sevilla','Osasuna','ТБ (1.5)',0.74,1.38,'PLAY',1)")
    db.execute("INSERT INTO picks (source, kickoff, home, away, bet, prob, price, status, result) "
               "VALUES ('footy','2026-10-26T20:00:00Z','PSG','Lyon','ИТБ2 (0.5)',0.66,1.53,'PLAY',0)")
    t = picks.day_text(db, "2026-10-26")
    assert "@ 1.38 · 74% [PLAY]" in t and "· 66%" in t
    assert "1 из 2</b> (ждали ~1.4 по моим %)" in t


def test_split_advice():
    from footy.coupon import Coupon, Priced, split_advice
    good = lambda p, k: Priced("A — B", ["ТМ 3.5"], k, p)
    # три ноги около честной, экспресс заходит в ~27% — советуем разбить
    c = Coupon([good(0.65, 1.55), good(0.66, 1.50), good(0.64, 1.53)])
    t = split_advice(c)
    assert "Разбей на одинары" in t and "2.0 из 3" in t
    # слабая нога — называем её
    c = Coupon([good(0.80, 1.30), good(0.55, 1.60)])
    t = split_advice(c)
    assert "Слабые ноги" in t and "-8% у экспресса" in t
    # два хороших события с перевесом — молчим
    assert split_advice(Coupon([good(0.70, 1.50), good(0.72, 1.45)])) is None
    assert split_advice(Coupon([good(0.6, 1.7)])) is None


def test_settle_us_double_chance_and_zero_handicap():
    from footy.picks import settle_us, REG_MARK
    assert settle_us(f"1X {REG_MARK}", "Вегас", "Оттава", 3, 3, (2, 2)) == 1.0
    assert settle_us(f"X2 {REG_MARK}", "Вегас", "Оттава", 3, 1, (3, 1)) == 0.0
    assert settle_us(f"Фора Баффало 0 {REG_MARK}", "Сан-Хосе", "Баффало", 3, 2, (2, 2)) == 0.5


def test_combos_off_in_advice_by_default():
    from footy import cards
    assert cards.COMBOS_ON is False      # включаются только FOOTY_COMBOS=1


def test_market_rules():
    from footy.cards import market_ok
    assert not market_ok({"group": "1x2", "prob": 0.70})
    assert market_ok({"group": "dc", "prob": 0.80})
    assert not market_ok({"group": "btts", "prob": 0.66})
    assert market_ok({"group": "btts", "prob": 0.71})
    assert not market_ok({"group": "goals", "prob": 0.60})
    assert market_ok({"group": "corners", "prob": 0.50})
    assert not market_ok({"group": "cards", "prob": 0.60}, "PLAY")
    from footy.us_ru import cheap_total

    class B:
        key, prob = ("regtot", "over", "3.5"), 0.85
    assert cheap_total(B(), -0.03) and not cheap_total(B(), 0.0)


def test_split_advice_three_legs_even_if_fair():
    from footy.coupon import Coupon, Priced, split_advice
    c = Coupon([Priced("A — B", ["x"], 1.50, 0.70), Priced("C — D", ["y"], 1.50, 0.70),
                Priced("E — F", ["z"], 1.50, 0.70)])          # каждая нога +5%
    t = split_advice(c)
    assert t and "пары по 2 события" in t
