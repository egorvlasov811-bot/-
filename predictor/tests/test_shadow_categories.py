"""👁️ Shadow-советы по категориям EV + 💎 premium-кандидаты в morning_report
(спека 22.12, дефолты пользователя): 💎≥8%, ✅3–8%, ⚠️<3%; n/won/lost/void/open,
winrate=won/(won+lost), avg CLV по ненулевым; список конкретных ног с
✅/❌/↩️/⏳. Premium-блок: vbank_cands src='ru', padj≥0.80, price≥1.25, ev>0,
used + исход из real_bets для used=1. Только отображение: агрегат shadow и
реальный блок не меняются."""
import json
from datetime import datetime, timezone

from footy import advice_journal as aj, hockey_journal as hj
from footy import real_bets as rb, settle_loop, vbank

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
DAY = "2026-12-21"
HOME, AWAY = "Boston Bruins", "Toronto Maple Leafs"


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "sc.db"))
    db.executescript(hj.SCHEMA)
    db.executescript(rb.SCHEMA)
    db.executescript(vbank.SCHEMA)
    vbank._migrate(db)
    return db


def _cand(db, bet, padj, price, ev, used=0, src="ru", key=("ml", "home", "")):
    db.execute("INSERT INTO vbank_cands (day, kickoff, home, away, bet, grp, "
               "sport, prob, padj, price, book, ev, used, src, ref, ts) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (DAY, DAY + "T20:00:00Z", HOME, AWAY, bet, "ml", "hockey",
                padj, padj, price, "pari", ev, used, src,
                json.dumps({"k": "us", "sp": "hockey", "key": list(key)}),
                NOW.isoformat()))


def _shadow(db, ev, result, clv=None, date=DAY, origin="shadow", market="ml",
            side="home"):
    db.execute("INSERT INTO real_bets (created_at, date, sport, match, market, "
               "side, point, stake_pct, odds, ev, actual_result, clv, origin) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (NOW.isoformat(), date, "nhl", f"{HOME} vs {AWAY}", market, side,
                "", 0.0, 1.9, ev, result, clv, origin))


def test_categories_counts_and_leg_marks(tmp_path):
    db = _db(tmp_path)
    _shadow(db, 0.10, "won", 0.02)
    _shadow(db, 0.08, "lost", -0.01)
    _shadow(db, 0.05, "won")
    _shadow(db, 0.03, "void")
    _shadow(db, 0.02, "lost")
    _shadow(db, None, "open")
    _shadow(db, 0.10, "won", origin="strategy")   # не shadow — мимо категорий
    _shadow(db, 0.10, "won", date="2026-12-20")   # другой день — мимо
    db.commit()
    cats = settle_loop.shadow_categories(db, DAY)
    assert [c["name"] for c in cats] == ["💎 ВАЛУЙ", "✅ МОЖНО", "⚠️ СЛАБЫЙ"]
    v, m, w = cats
    assert (v["n"], v["won"], v["lost"], v["void"], v["open"]) == (2, 1, 1, 0, 0)
    assert v["winrate"] == 0.5 and abs(v["avg_clv"] - 0.005) < 1e-9
    assert v["clv_n"] == 2
    assert (m["n"], m["won"], m["void"], m["open"]) == (2, 1, 1, 0)
    assert m["winrate"] == 1.0 and m["avg_clv"] is None   # void не в winrate
    assert (w["n"], w["lost"], w["open"]) == (2, 1, 1)
    assert w["winrate"] == 0.0
    text = settle_loop.render_shadow_cats(cats)
    assert "💎 ВАЛУЙ: n=2, ✅1 ❌1 ↩️0 ⏳0, winrate 50%, avg CLV +0.5% (n=2)" in text
    assert f"✅ {HOME} vs {AWAY}: ml home EV+10% CLV+2.0%" in text
    assert f"❌ {HOME} vs {AWAY}: ml home EV+8% CLV-1.0%" in text
    assert f"↩️ {HOME} vs {AWAY}: ml home EV+3%" in text
    assert f"⏳ {HOME} vs {AWAY}: ml home EV+0%" in text
    db.close()


def test_premium_cands_filter_used_and_result(tmp_path):
    db = _db(tmp_path)
    _cand(db, "П1", 0.85, 1.40, 0.05, used=1)
    _cand(db, "ТБ 5.5", 0.82, 1.30, 0.03, used=1, key=("totals", "over", "5.5"))
    _cand(db, "П2", 0.80, 1.25, 0.01)                 # границы включены
    _cand(db, "мимо p", 0.79, 1.40, 0.05)
    _cand(db, "мимо кэф", 0.85, 1.24, 0.05)
    _cand(db, "мимо EV", 0.85, 1.40, 0.0)
    _cand(db, "мимо best", 0.85, 1.40, 0.05, src="best")
    _shadow(db, 0.05, "won", origin="strategy")       # real_bets для used=1
    db.commit()
    rows = settle_loop.premium_legs(db, DAY)
    assert [c["bet"] for c in rows] == ["П1", "ТБ 5.5", "П2"]
    assert rows[0]["result"] == "won"                 # join real_bets по ref.key
    assert rows[1]["result"] is None                  # used=1, но строки нет
    assert rows[2]["result"] is None                  # used=0 — join не делаем
    text = settle_loop.render_premium_legs(rows)
    assert "*💎 Premium-ноги (p≥80%, кэф≥1.25, EV>0):*" in text
    assert f"• {HOME} — {AWAY}: П1 p85% @1.40 EV+5.0% used=1 ✅" in text
    assert f"• {HOME} — {AWAY}: ТБ 5.5 p82% @1.30 EV+3.0% used=1" in text
    assert f"• {HOME} — {AWAY}: П2 p80% @1.25 EV+1.0% used=0" in text
    assert "мимо" not in text
    assert "нет premium-кандидатов за день" in settle_loop.render_premium_legs([])
    db.close()


def test_morning_report_blocks_and_aggregate_unchanged(tmp_path):
    db = _db(tmp_path)
    _shadow(db, 0.10, "won", 0.02)
    _shadow(db, 0.02, "lost")
    _cand(db, "П1", 0.85, 1.40, 0.05, used=1)
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["shadow_cats"] and rep["premium_legs"]
    text = settle_loop.render_report(rep)
    assert "*👁️ Shadow-советы по категориям:*" in text
    assert "*💎 Premium-ноги (p≥80%, кэф≥1.25, EV>0):*" in text
    assert "👁️ Shadow (аналитика): 2 ставок, 1 зашло (50%)" in text   # агрегат цел
    db.close()


def test_leg_list_capped_with_remainder(tmp_path):
    db = _db(tmp_path)
    for i in range(12):
        _shadow(db, 0.01, "lost", market=f"m{i}")
    db.commit()
    cats = settle_loop.shadow_categories(db, DAY)
    assert cats[2]["n"] == 12
    text = settle_loop.render_shadow_cats(cats)
    assert text.count(" EV+1%") == 10
    assert "… ещё 2 ног" in text
    db.close()


def test_value_top10_order_fields_and_window(tmp_path):
    db = _db(tmp_path)
    for i in range(12):                      # 12 валуйных → топ-10 по EV DESC
        _shadow(db, 0.05 + i * 0.01, "won" if i % 2 else "lost",
                clv=0.01 if i % 2 else None, market=f"m{i}")
    _shadow(db, 0.049, "won")                # ниже порога 5% — мимо
    _shadow(db, 0.30, "won", date="2026-12-13")   # старше 7 дней — мимо
    _shadow(db, 0.30, "won", origin="strategy")   # не shadow — мимо
    db.commit()
    rows = settle_loop.value_top(db, DAY)
    assert len(rows) == 10
    assert [r["ev"] for r in rows] == sorted((r["ev"] for r in rows), reverse=True)
    assert rows[0]["ev"] == 0.16 and rows[-1]["ev"] == 0.07
    text = settle_loop.render_value_top(rows)
    assert "*📊 Топ-10 валуйных советов (EV≥5%) за 7 дней:*" in text
    assert f"• {DAY} {HOME} vs {AWAY}: m11 home @1.90 EV+16.0% ✅ CLV+1.0%" in text
    assert f"• {DAY} {HOME} vs {AWAY}: m10 home @1.90 EV+15.0% ❌ CLV —" in text
    assert "m0 " not in text and "EV+4.9%" not in text
    assert "2026-12-13" not in text
    db.close()


def test_empty_day_renders_empty_strings(tmp_path):
    db = _db(tmp_path)
    rep = settle_loop.morning_report(db, date="2026-12-20", now=NOW)
    text = settle_loop.render_report(rep)
    assert "нет shadow-советов за день" in text
    assert "нет валуйных shadow-советов за 7 дней" in text
    assert "нет premium-кандидатов за день" in text
    db.close()
