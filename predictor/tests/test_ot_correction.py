"""OT-коррекция мнения модели (19.12): только regsp point=0 и regdc side='12',
порог ot_prob > 0.4, максимум −15% при 1.0. Точечный override shadow-правила
(решение пользователя); остальные рынки, PDO, blend, overconfidence не тронуты."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from footy import dashboard, model_audit as ma, preliminary_picks as pp, team_form, value, vbank

NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)


def test_formula_threshold_and_cap():
    f, k = value.apply_ot_correction(0.76, 0.3, 0.3, "regsp", "home", "0")
    assert k == pytest.approx(0.95) and f == pytest.approx(0.76 * 0.95)
    assert value.apply_ot_correction(0.76, 0.3, 0.3, "regsp", "home", "1.5") == (0.76, 1.0)
    assert value.apply_ot_correction(0.76, 0.2, 0.2, "regdc", "12", "") == (0.76, 1.0)
    f, k = value.apply_ot_correction(0.76, 0.3, 0.3, "regdc", "12", "")
    assert k == pytest.approx(0.95)
    assert value.apply_ot_correction(0.76, 0.3, 0.3, "ml", "home", "") == (0.76, 1.0)
    assert value.apply_ot_correction(0.76, 0.3, 0.3, "regdc", "1X", "") == (0.76, 1.0)
    assert value.apply_ot_correction(0.76, None, None, "regsp", "home", "0") == (0.76, 1.0)
    f, k = value.apply_ot_correction(0.8, 0.6, 0.4, "regsp", "away", "0")
    assert k == pytest.approx(0.85)                      # ot_prob=1.0 → максимум


def _form(db, teams, rate, when):
    db.executescript(team_form.SCHEMA)
    for t in teams:
        db.execute("INSERT INTO nhl_team_form (team, taken_at, ot_rate, goalie_status) "
                   "VALUES (?,?,?,'confirmed')", (t, when.isoformat(), rate))
    db.commit()


def test_preliminary_ev_payload_and_render(tmp_path):
    from test_preliminary_picks import NOW as PNOW, _db, _seed
    db, _path = _db(tmp_path)
    _seed(db)
    db.execute("INSERT INTO nhl_lines (snapshot_id, game_id, market, side, point, "
               "fair, best, ru) VALUES (1, 1, 'regsp', 'home', '0', .6, 1.5, 1.5)")
    db.execute("INSERT INTO nhl_picks (snapshot_id, game_id, label, market, side, "
               "point, price, prob, model, ev, confidence) VALUES (1, 1, "
               "'Фора Колорадо 0 (осн. время)', 'regsp', 'home', '0', 1.5, .7, .7, .05, '')")
    db.commit()
    base = {p["label"]: p for p in pp.collect_picks(db, now=PNOW)}
    _form(db, ("Колорадо", "Айлендерс"), 0.3, PNOW)
    legs = pp.collect_picks(db, now=PNOW)
    reg = next(p for p in legs if p["market"] == "regsp")
    assert reg["ot_correction_applied"] is True
    assert reg["ot_correction_factor"] == pytest.approx(0.95)
    assert reg["ev"] == pytest.approx(0.7 * 0.95 * 1.5 - 1)
    assert base[reg["label"]]["ev"] == pytest.approx(0.7 * 1.5 - 1)
    for p in legs:                       # рынки без коррекции — EV не изменился
        if p["market"] != "regsp":
            assert p["ev"] == base[p["label"]]["ev"]
            assert p["ot_correction_applied"] is False
    assert "⚠️ OT-коррекция: fair снижен на 5%" in pp.render(legs)
    db.close()


def _cand(db, ko, padj, price, src="ru"):
    ref = json.dumps({"k": "us", "conf": True, "key": ["regsp", "home", "0"]})
    db.execute("INSERT INTO vbank_cands (day, kickoff, competition, home, away, bet, "
               "grp, sport, prob, padj, price, book, ev, ref, ts, src) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ko[:10], ko, "NHL", "H", "A", "Фора H 0 (осн. время)", "goals",
                "hockey", padj, padj, price, "pari", padj * price - 1, ref,
                NOW.isoformat(), src))
    db.commit()


def _reset(db):
    db.execute("DELETE FROM coupons")
    db.execute("UPDATE vbank_cands SET used=0")
    db.commit()


def test_sandbox_gate_flip(tmp_path):
    db = vbank.connect(str(tmp_path / "s.db"))
    ko = (NOW + timedelta(hours=2)).isoformat()
    _cand(db, ko, 0.70, 1.6)                 # EV +12%, edge 7.5 п.п. — проходит
    assert vbank.decide(db, NOW) == 1
    _reset(db)
    _form(db, ("H", "A"), 0.3, NOW)          # 0.665 → EV +6.4% < 8% (NHL) — нет
    assert vbank.decide(db, NOW) == 0
    db.close()


def test_premium_gate_flip(tmp_path):
    db = vbank.connect(str(tmp_path / "p.db"))
    ko = (NOW + timedelta(minutes=40)).isoformat()
    _cand(db, ko, 0.81, 1.4)
    assert vbank.premium_decide(db, NOW) == 1
    _reset(db)
    _form(db, ("H", "A"), 0.3, NOW)          # 0.7695 < 0.80 — вне премиума
    assert vbank.premium_decide(db, NOW) == 0
    db.close()


def test_board_payload_flag(tmp_path):
    db = vbank.connect(str(tmp_path / "b.db"))
    # зеркало борда фильтрует kickoff > РЕАЛЬНОГО now — якорь только от него
    ko = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    _cand(db, ko, 0.81, 1.4)
    # зеркало берёт реальный now: строка формы должна быть не позже него
    _form(db, ("H", "A"), 0.3, datetime.now(timezone.utc) - timedelta(hours=1))
    b = dashboard._premium_board(db, ma.rules(db))
    leg = b["windows"][0]["legs"][0]
    assert leg["ot_correction_applied"] is True
    assert leg["ot_correction_factor"] == pytest.approx(0.95)
    assert leg["premium"] is False           # скорректированный p вне коридора
    db.close()
