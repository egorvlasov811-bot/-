"""Справка «ИТБ обеих команд»: EV = p_model*price-1, бейджи (💎/⚠️/◽),
периодные ИТБ из extra_lines, обратная совместимость «цена не установлена».
Офлайн: только чтение БД (гард conftest)."""
from datetime import datetime, timedelta, timezone

from footy import hockey_journal as hj, itb_reference as ir

NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
HOME, AWAY = "New Jersey Devils", "Toronto Maple Leafs"


def _db(tmp_path):
    db = hj.connect(str(tmp_path / "itb.db"))
    start = (NOW + timedelta(hours=5)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (1, ?, 7, ?, ?, ?)", (NOW.isoformat(), HOME, AWAY, start))
    # основная ИТБ хозяев 2.5: p .646, кэф 1.85 → EV +19.5% → 💎
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '2.5', "
               ".69, NULL, 1.85)")
    db.execute("INSERT INTO nhl_picks VALUES (1, 7, 'NJD ИТБ 2.5', 'team', "
               "'home_over', '2.5', 1.85, .69, .646, .195, '')")
    # ИТБ гостей 3: p .72, кэф 1.30 → EV -6.4% → ◽ только вероятная
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'away_over', '3', "
               ".70, NULL, 1.30)")
    db.execute("INSERT INTO nhl_picks VALUES (1, 7, 'TOR ИТБ 3', 'team', "
               "'away_over', '3', 1.30, .70, .72, -.064, '')")
    # ИТБ гостей 2.5: p .85, кэф 1.10 → EV -6.5% → ⚠️ переоценка
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'away_over', '2.5', "
               ".84, NULL, 1.10)")
    db.execute("INSERT INTO nhl_picks VALUES (1, 7, 'TOR ИТБ 2.5', 'team', "
               "'away_over', '2.5', 1.10, .84, .85, -.065, '')")
    # ИТБ хозяев 3.5 без цены → «цена не установлена»
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '3.5', "
               ".49, NULL, NULL)")
    db.execute("INSERT INTO nhl_picks VALUES (1, 7, 'NJD ИТБ 3.5', 'team', "
               "'home_over', '3.5', NULL, .49, .50, NULL, '')")
    # линия без модельного пика → честная линия «(рынок)», без бейджа модели
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'team', 'home_over', '4', "
               ".37, NULL, 2.6)")
    # периодный ИТБ 1-го периода из extra_lines (game_id — хэш, стык по именам)
    db.execute("INSERT INTO extra_lines (id, sport, game_id, taken_at, market, side, "
               "point, fair, ru, ev, home, away, start) VALUES (1, 'hockey', 'hash', "
               "?, 'team_totals_p1', 'team1_over', '0.5', .72, 1.40, .008, ?, ?, ?)",
               (NOW.isoformat(), HOME, AWAY, start))
    db.commit()
    return db


def test_ev_badges_sort_and_period(tmp_path):
    db = _db(tmp_path)
    ms = ir.collect(db, now=NOW)
    assert len(ms) == 1
    m = ms[0]
    assert abs(m["lines"][0]["ev"] - (0.646 * 1.85 - 1)) < 1e-9
    assert [l["badge"] for l in m["lines"]] == ["value", "", "prob", "over", ""]
    assert m["lines"][1]["model"] is False           # рыночная строка без бейджа
    assert m["lines"][-1]["ev"] is None              # без цены EV не считается
    assert len(m["period"]) == 1 and m["period"][0]["period"] == 1
    assert m["period"][0]["model"] is False          # rolling-оценки нет → рынок
    text = ir.render(ms)
    assert "ИТБ 2.5 · основное время 64.6% · кэф 1.85 · EV +19.5% 💎" in text
    assert "⚠️" in text and "◽" in text
    assert "цена не установлена" in text
    assert "1-й период ИТБ 0.5 (рынок) · 72.0% · кэф 1.40 · EV +0.8%" in text
    assert "ИТБ 4 · основное время (рынок) 37.0% · кэф 2.60" in text
    assert "📊 PDO:" in text and "🥅 Вратари:" in text


def test_light_snapshot_falls_back_to_full(tmp_path):
    """Лёгкий/динамический снимок без рынка team → линии из последнего полного."""
    db = _db(tmp_path)
    later = (NOW + timedelta(hours=1)).isoformat()
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (2, ?, 7, ?, ?, ?)",
               (later, HOME, AWAY, (NOW + timedelta(hours=5)).isoformat()))
    db.execute("INSERT INTO nhl_lines VALUES (2, 7, 'ml', 'home', '', .7, 1.45, 1.45)")
    db.commit()
    m = ir.collect(db, now=NOW + timedelta(hours=1))[0]
    assert m["taken_at"] == later
    assert m["lines_taken_at"] == NOW.isoformat()    # fallback на снимок 1
    assert len(m["lines"]) == 5
    assert "последний с рынком team" in ir.render([m])


def test_value_only_and_no_price_compat(tmp_path):
    db = _db(tmp_path)
    vo = ir.collect(db, now=NOW, value_only=True)
    assert len(vo) == 1
    assert [l["badge"] for l in vo[0]["lines"]] == ["value"]
    assert vo[0]["period"] == []                     # периодный не валуй — скрыт
    # матч совсем без цен: обратная совместимость
    db.execute("INSERT INTO nhl_snapshots (id, taken_at, game_id, home, away, start) "
               "VALUES (2, ?, 8, 'Boston Bruins', 'Chicago Blackhawks', ?)",
               (NOW.isoformat(), (NOW + timedelta(hours=6)).isoformat()))
    db.execute("INSERT INTO nhl_lines VALUES (2, 8, 'team', 'home_over', '2.5', "
               ".6, NULL, NULL)")
    db.execute("INSERT INTO nhl_picks VALUES (2, 8, 'BOS ИТБ 2.5', 'team', "
               "'home_over', '2.5', NULL, .6, .70, NULL, '')")
    db.commit()
    ms = ir.collect(db, now=NOW)
    bos = next(m for m in ms if m["game_id"] == 8)
    assert bos["lines"][0]["price"] is None and bos["lines"][0]["ev"] is None
    assert "цена не установлена" in ir.render([bos])
    assert ir.collect(db, now=NOW, value_only=True)[0]["game_id"] == 7


def test_dashboard_and_cli_wiring(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "footy" / "static" / "dashboard.html").read_text(encoding="utf-8")
    assert 'id="itbref"' in html and "/api/itb-reference" in html
    assert ".badge.value" in html and ".badge.over" in html
    web = (root / "footy" / "web.py").read_text(encoding="utf-8")
    assert 'url.path == "/api/itb-reference"' in web
    cli = (root / "footy" / "cli.py").read_text(encoding="utf-8")
    assert 'sub.add_parser("itb-reference"' in cli
