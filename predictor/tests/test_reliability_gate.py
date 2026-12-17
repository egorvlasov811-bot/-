"""Гейт/бейдж reliability (model_audit.rules) + joint debias комбо ровно один раз.

Гейт: значимый бакет Δ≤−3 п.п. — ноги не для банка, пока CLV real_bets в
бакете не подтверждён (n≥30 и mean>0). Бейдж: Δ>+5 п.п. — только отображение.
Только чтение/запись локальной БД — 0 запросов к API (офлайн-гард conftest)."""
from datetime import datetime, timedelta, timezone

from footy import (combo, daily_alerts, dashboard, model_audit as ma,
                   real_bets as rb, stake, value_bets as vb)

NOW = datetime.now(timezone.utc)


def _db(tmp_path):
    from footy import hockey_journal as hj, picks
    path = str(tmp_path / "g.db")
    db = picks.connect(path)
    db.executescript(rb.SCHEMA)
    hj.connect(path).close()
    return db


def _seed_buckets(db):
    # бакет 0–50: заявлено 45%, факт 40% (16/40) → Δ−5.0, значимо
    for i in range(40):
        db.execute("INSERT INTO picks (created_at, source, sport, home, away, "
                   "kickoff, bet, grp, prob, price, result) VALUES "
                   "('2026-12-01T00:00:00+00:00', 'sandbox', 'hockey', 'H', 'A', "
                   "'2026-12-02T00:00:00Z', 'Победа H', 'outcome', 0.45, 2.2, ?)",
                   (1 if i < 16 else 0,))
    # бакет 60–70: заявлено 65%, факт 72.5% (29/40) → Δ+7.5, значимо
    for i in range(40):
        db.execute("INSERT INTO picks (created_at, source, sport, home, away, "
                   "kickoff, bet, grp, prob, price, result) VALUES "
                   "('2026-12-01T00:00:00+00:00', 'sandbox', 'hockey', 'H', 'A', "
                   "'2026-12-02T00:00:00Z', 'ТБ 5.5', 'goals', 0.65, 1.8, ?)",
                   (1 if i < 29 else 0,))
    db.commit()


def _confirm_clv(db, n=30, clv=0.02):
    for i in range(n):
        db.execute('INSERT INTO real_bets (created_at, date, sport, "match", '
                   "market, stake_pct, odds, fair_prob, actual_result, clv) "
                   "VALUES ('2026-12-10T00:00:00+00:00', '2026-12-10', 'NHL', "
                   "'H vs A', 'ml', 0.005, 2.2, 0.45, 'won', ?)", (clv,))
    db.commit()


def _seed_lines(db, prob=0.45, price=2.4):
    start = (NOW + timedelta(hours=3)).isoformat()
    for gid, (h, a) in enumerate([("H1", "A1"), ("H2", "A2")], 1):
        db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, "
                   "start) VALUES (?,?,?,?,?,?)",
                   (gid, NOW.isoformat(), gid, h, a, start))
        db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, "
                   "point, fair, best, ru) VALUES (?,?,?,?,?,?,?,?)",
                   (gid, gid, "ml", "home", "", prob, price, price))
    db.commit()


def test_rules_gate_badge_and_clv_release(tmp_path):
    db = _db(tmp_path)
    _seed_buckets(db)
    rules = ma.rules(db)
    by = {r["bucket"]: r for r in rules}
    assert by["0–50%"]["gate"] and not by["0–50%"]["confirmed"]
    assert by["0–50%"]["clv_n"] == 0
    assert by["60–70%"]["badge"] and "занижает" in by["60–70%"]["badge"]
    assert not by["60–70%"]["gate"]
    assert ma.gate_for(rules, 0.45) and ma.gate_for(rules, 0.65) is None
    assert ma.badge_for(rules, 0.65) and ma.badge_for(rules, 0.45) is None
    # CLV не подтверждён (n<30) — гейт держится
    _confirm_clv(db, n=29)
    assert ma.gate_for(ma.rules(db), 0.45)
    # n≥30 и положительный CLV — гейт снят
    _confirm_clv(db, n=1)
    r = ma.gate_for(ma.rules(db), 0.45)
    assert r is None
    # отрицательный CLV при n≥30 — гейт остаётся
    db.execute("UPDATE real_bets SET clv=-0.02")
    db.commit()
    assert ma.gate_for(ma.rules(db), 0.45)
    text = ma.render(ma.audit(db), ma.inputs(db))
    assert "ГЕЙТ" in text and "не коррекция p" in text


def test_gate_blocks_value_express_legs_until_clv_confirmed(tmp_path):
    db = _db(tmp_path)
    _seed_buckets(db)
    _seed_lines(db)                       # ноги p=0.45, кэф 2.4, EV ноги +8%
    assert vb.find_value_expresses(db, now=NOW) == []
    _confirm_clv(db)                      # CLV бакета подтверждён
    exps = vb.find_value_expresses(db, now=NOW)
    assert len(exps) >= 1                 # ноги снова в отборе


def test_badge_display_only_stake_unchanged(tmp_path):
    db = _db(tmp_path)
    _seed_buckets(db)
    row = {"league": "NHL", "home": "H", "away": "A",
           "start": (NOW + timedelta(hours=3)).isoformat(), "market": "ml",
           "side": "home", "point": "", "prob": 0.65, "odds": 1.7, "ru": 1.7,
           "ev": 0.65 * 1.7 - 1}
    passed, lottery, gated = vb.apply_card_filter(db, [row])
    assert len(passed) == 1 and not gated
    r = passed[0]
    assert r["badge"] and "кандидат на проверку" in r["badge"]
    assert r["stake_pct"] == vb.stake_pct(r["ev"])      # бейдж стейк не меняет
    assert r["prob"] == 0.65                            # p для EV не меняется
    text = daily_alerts.render(passed)
    assert "◽" in text and "занижает" in text
    # гейт-нога в рассылке — отдельный блок «переоценка модели», не валуи
    g = ma.gate_for(ma.rules(db), 0.45)
    gated_row = {**row, "prob": 0.45, "prob_raw": 0.45, "odds": 2.4,
                 "ev": 0.45 * 2.4 - 1, "gate": g}
    text = daily_alerts.render([], gated=[gated_row])
    assert "Переоценка модели (не для банка)" in text
    assert "бакет 0–50%" in text and "не для банка" in text


def test_joint_debias_once_p6(tmp_path):
    # де-байас верхнего бакета один раз: сырая 0.85 → 0.82
    assert abs(vb.debias(0.85) - 0.82) < 1e-9
    rec = stake.recommend(0.85, 1.9, mode="kelly")
    assert abs(rec["p_used"] - 0.82) < 1e-9
    # две ноги с сырой p=0.85 → joint из 0.82, не из 0.85
    legs = [{"p": vb.debias(0.85), "type_key": ("itb", 1, "over")},
            {"p": vb.debias(0.85), "type_key": ("itb", 2, "over")}]
    j, corr = combo.joint_prob(legs)
    assert abs(j - 0.82 * 0.82) < 1e-9 and corr == "низкая"
    # второй вызов (debias=False) не меняет p — де-байас не задваивается
    rec2 = stake.recommend(j, 3.61, mode="kelly", debias=False)
    assert abs(rec2["p_used"] - j) < 1e-9


def test_dashboard_payload_gate_badge(tmp_path):
    db = _db(tmp_path)
    _seed_buckets(db)
    _seed_lines(db, prob=0.65, price=1.7)
    d = dashboard.collect(str(tmp_path / "g.db"))
    assert any(r["gate"] for r in d["reliability_rules"])
    assert "gated" in d
    assert any(s["main"].get("badge") for s in d["selections"])
    # гейт-ноги не показываются как value-тень
    for s in d["selections"]:
        for sh in s["shadows"]:
            assert not ma.gate_for(d["reliability_rules"], sh["prob"])
