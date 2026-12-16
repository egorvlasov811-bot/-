"""Контур value betting: поиск валуев, лимиты дня, ставки source='value'."""
from datetime import datetime, timedelta, timezone

from footy import picks, value_bets as vb

NOW = datetime.now(timezone.utc)
DAY = (NOW + timedelta(days=1)).date().isoformat()


def _db(tmp_path):
    db = picks.connect(str(tmp_path / "v.db"))
    db.executescript("""
    CREATE TABLE nhl_snapshots (id INTEGER PRIMARY KEY, taken_at TEXT, game_id INTEGER,
      home TEXT, away TEXT, start TEXT, m_home REAL, f_home REAL, m_over55 REAL,
      g_home TEXT, g_away TEXT, g_confirmed INTEGER);
    CREATE TABLE nhl_lines (snapshot_id INTEGER, game_id INTEGER, market TEXT, side TEXT,
      point TEXT, fair REAL, best REAL, ru REAL);
    """)
    db.execute("INSERT INTO nhl_snapshots VALUES (1, ?, 7, 'H', 'A', ? || 'T02:00:00Z',"
               " NULL, NULL, NULL, NULL, NULL, NULL)", (NOW.isoformat(), DAY))
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'totals', 'over', '5.5', .48, 2.2, 2.1)")
    db.execute("INSERT INTO nhl_lines VALUES (1, 7, 'totals', 'under', '5.5', .52, 1.85, 1.8)")
    # старый снимок того же матча: дублей в выдаче быть не должно
    db.execute("INSERT INTO nhl_snapshots VALUES (0, ?, 7, 'H', 'A', ? || 'T02:00:00Z',"
               " NULL, NULL, NULL, NULL, NULL, NULL)", (NOW.isoformat(), DAY))
    db.execute("INSERT INTO nhl_lines VALUES (0, 7, 'totals', 'over', '5.5', .48, 2.2, 2.1)")
    db.execute("INSERT INTO nhl_lines VALUES (0, 7, 'totals', 'under', '5.5', .52, 1.85, 1.8)")
    db.commit()
    return db


def test_find_returns_future_values_without_duplicates(tmp_path):
    db = _db(tmp_path)
    rows = vb.find(db)
    assert len(rows) == 1                      # только последний снимок, один валуй
    r = rows[0]
    assert r["league"] == "NHL" and r["home"] == "H"
    assert round(r["ev"], 3) == round(0.48 * 2.2 - 1, 3)
    assert r["stake_pct"] == 0.007             # EV +5.6% > 4%


def test_stake_tiers():
    assert vb.stake_pct(0.045) == 0.007
    assert vb.stake_pct(0.035) == 0.005
    assert vb.stake_pct(0.01) == 0.003
    assert vb.stake_size(0.035) == 100.0       # 0.5% от 20 000


def test_place_today_respects_limits(tmp_path):
    db = _db(tmp_path)
    assert vb.place_today(db, bank=20000) == 1
    assert vb.place_today(db, bank=20000) == 0          # та же исход — не повторяем
    c = db.execute("SELECT * FROM coupons WHERE source='value'").fetchone()
    assert c["stake"] == 140 and c["price"] == 2.2      # 0.7% от 20 000
    # два луза подряд -> СТОП на день
    db.execute("UPDATE coupons SET result=0, payout=0")
    db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
               "VALUES (?, 'value', 100, 2.0, 'value')", (NOW.isoformat(),))
    db.execute("UPDATE coupons SET result=0, payout=0 WHERE id=last_insert_rowid()")
    db.commit()
    assert vb.place_today(db, rows=[{"league": "NHL", "start": DAY + "T03:00:00Z",
                                     "home": "X", "away": "Y", "market": "ml",
                                     "side": "home", "point": "", "prob": .5,
                                     "odds": 2.2, "ev": .1}], bank=20000) == 0


def test_no_day_limit_but_no_duplicates(tmp_path):
    """Лимита «4 в день» нет: 6 разных валуев ставятся все; повтор исхода нет."""
    db = _db(tmp_path)
    rows = [{"league": "NHL", "start": DAY + f"T0{i}:00:00Z", "home": f"H{i}",
             "away": f"A{i}", "market": "ml", "side": "home", "point": "",
             "prob": .5, "odds": 2.2, "ev": .1} for i in range(6)]
    assert vb.place_today(db, rows=rows, bank=20000) == 6
    assert vb.place_today(db, rows=rows, bank=20000) == 0


def test_find_decayed_flags_dead_value(tmp_path):
    """Кэф упал: на раннем снимке EV ≥3%, на последнем <2% -> decayed."""
    db = _db(tmp_path)
    # на последнем снимке кэф ТБ 6.5 упал до 1.80 (EV -12.7%), был 2.20
    db.execute("UPDATE nhl_lines SET best=1.80 WHERE snapshot_id=1 AND side='over'")
    db.commit()
    dec = vb.find_decayed(db)
    assert len(dec) == 1 and dec[0]["market"] == "totals" and dec[0]["side"] == "over"
    assert dec[0]["decay_from"] == 2.2 and dec[0]["ev"] < 0.02
    from footy.daily_alerts import render
    text = render([], dec)
    assert "Кэф упал, EV исчез" in text and "2.20" in text
