"""Журнал советов модели и зашедших событий песочницы (advice_journal)."""
import json
from datetime import datetime, timedelta, timezone

from footy import advice_journal as aj, cli, picks, sandbox as sb
from tests.test_sandbox import RB, Res, _ev

NOW = datetime.now(timezone.utc).replace(microsecond=0)
KO = NOW + timedelta(hours=5)


def test_tips_logged_on_add_and_updated_on_settle(tmp_path):
    db = aj.connect(str(tmp_path / "aj.db"))
    pid = picks.add_pick(db, source="value", home="Nashville", away="Chicago",
                         kickoff=KO.isoformat(), bet="ТБ 5.5", prob=0.54,
                         price=2.05, stake=100, status="VALUE")
    picks.add_pick(db, source="user", home="A", away="B", kickoff=KO.isoformat(), bet="П1")
    rows = db.execute("SELECT * FROM betting_journal WHERE kind='tip'").fetchall()
    assert len(rows) == 1 and rows[0]["ref_id"] == pid and rows[0]["result"] is None

    db.execute("UPDATE picks SET result=1.0 WHERE id=?", (pid,))
    db.commit()
    aj.sync(db, NOW)
    row = db.execute("SELECT * FROM betting_journal WHERE kind='tip' AND ref_id=?",
                     (pid,)).fetchone()
    assert row["result"] == 1.0 and row["profit"] == 105.0
    # повторная синхронизация не плодит дубли
    aj.sync(db, NOW)
    assert db.execute("SELECT COUNT(*) FROM betting_journal").fetchone()[0] == 1


def test_sandbox_wins_recorded_automatically(tmp_path, monkeypatch):
    monkeypatch.setenv("FOOTY_SANDBOX_IDS", "111")
    db = sb.connect(str(tmp_path / "sb.db"))
    cat = sb.Catalog(RB(), clock=lambda: 0)
    ars, bay = _ev(cat, "Арсенал"), _ev(cat, "Бавария")
    # выигравший одинар и проигравший экспресс
    sb.place(db, cat, sb.CLAUDE, [{"id": ars["id"], "key": "1x2.home"}], 200, now=NOW)
    sb.place(db, cat, sb.CLAUDE, [{"id": ars["id"], "key": "1x2.home"},
                                  {"id": bay["id"], "key": "1x2.home"}], 200, now=NOW)
    closed = sb.settle(db, Res(), KO + timedelta(hours=3))
    assert len(closed) == 2
    wins = db.execute("SELECT * FROM betting_journal WHERE kind='sandbox_win'").fetchall()
    losses = db.execute("SELECT * FROM betting_journal WHERE kind='sandbox_loss'").fetchall()
    assert len(wins) == 1 and wins[0]["uid"] == 0
    assert wins[0]["payout"] == 400.0 and wins[0]["profit"] == 200.0
    assert "Арсенал—Челси" in wins[0]["bet"]
    assert len(losses) == 1 and losses[0]["profit"] == -200.0


def test_daily_pnl_stress_test_diversification(tmp_path):
    """Стресс-тест: NHL 1/4 (−1.35% банка) + NBA 2/4 (+1.83% банка) = +0.48% банка."""
    from footy import daily_alerts, value_bets as vb
    db = aj.connect(str(tmp_path / "pnl.db"))
    # дата относительно now: daily_pnl(days=7) не видит запиненный прошлый день
    day = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
    db.execute("INSERT INTO settings VALUES ('bankroll', ?)", (json.dumps({"amount": 20000, "auto": False}),))
    specs = [("NHL", f"N{i}", 1.30, 1 if i == 0 else 0) for i in range(4)] + \
            [("NBA", f"B{i}", 3.83, 1 if i < 2 else 0) for i in range(4)]
    for sport, home, odds, res in specs:
        cid = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                         "VALUES (?, 'value', 100, ?, 'value')",
                         (f"{day}T08:00:00+00:00", odds)).lastrowid
        pid = picks.add_pick(db, source="value", coupon_id=cid, home=home, away=home + " Opp",
                             kickoff=f"{day}T20:00:00Z", bet="П1", prob=0.4,
                             price=odds, stake=100, sport="hockey" if sport == "NHL" else "basketball")
        db.execute("UPDATE picks SET result=? WHERE id=?", (res, pid))
        db.execute("UPDATE coupons SET result=?, payout=?, settled_at=? WHERE id=?",
                   (res, 100 * odds * res, f"{day}T23:00:00+00:00", cid))
    db.commit()
    rows = aj.daily_pnl(db, days=7)
    assert len(rows) == 1
    scopes = {s["scope"]: s for s in rows[0]["scopes"]}
    assert scopes["NHL"]["profit"] == -270.0 and abs(scopes["NHL"]["bank_pct"] - (-0.0135)) < 1e-9
    assert scopes["NBA"]["profit"] == 366.0 and abs(scopes["NBA"]["bank_pct"] - 0.0183) < 1e-9
    assert rows[0]["total"]["profit"] == 96.0 and abs(rows[0]["total"]["bank_pct"] - 0.0048) < 1e-9
    logged = db.execute("SELECT scope, profit FROM daily_risk_log WHERE day=? ORDER BY scope",
                        (day,)).fetchall()
    assert {r["scope"]: r["profit"] for r in logged} == {"NHL": -270.0, "NBA": 366.0, "total": 96.0}
    text = aj.render_daily(rows)
    assert "NHL" in text and "NBA" in text and "+0.5% банка" in text

    # daily_alerts при 2 лузах подряд показывает СТОП и 0% ставки
    db.execute("UPDATE coupons SET result=0.0, payout=0.0 WHERE id IN (1, 2)")
    db.commit()
    assert vb._stopped_today(db, day)
    msg = daily_alerts.render([{"league": "NHL", "home": "H", "away": "A", "prob": 0.5,
                                "market": "ml", "side": "home", "point": "",
                                "odds": 2.1, "ev": 0.05, "stake_pct": 0.007,
                                "start": f"{day}T20:00:00Z"}], stopped=True)
    assert "⛔ *СТОП на сегодня" in msg and "0% (СТОП)" in msg


def _settled_day(db, day):
    """День с рассчитанными купонами value: NHL 1/2, NBA 1/1 (банк 20 000)."""
    db.execute("INSERT INTO settings VALUES ('bankroll', ?)",
               (json.dumps({"amount": 20000, "auto": False}),))
    for sport, home, odds, res in (("hockey", "N1", 1.9, 1), ("hockey", "N2", 1.9, 0),
                                   ("basketball", "B1", 2.1, 1)):
        cid = db.execute("INSERT INTO coupons (created_at, source, stake, price, note) "
                         "VALUES (?, 'value', 100, ?, 'value')",
                         (f"{day}T08:00:00+00:00", odds)).lastrowid
        pid = picks.add_pick(db, source="value", coupon_id=cid, home=home, away=home + " Opp",
                             kickoff=f"{day}T20:00:00Z", bet="П1", prob=0.5,
                             price=odds, stake=100, sport=sport)
        db.execute("UPDATE picks SET result=? WHERE id=?", (res, pid))
        db.execute("UPDATE coupons SET result=?, payout=?, settled_at=? WHERE id=?",
                   (res, 100 * odds * res, f"{day}T23:00:00+00:00", cid))
    db.commit()


def test_alerts_block_summary(tmp_path):
    from footy import daily_alerts
    db = aj.connect(str(tmp_path / "ab.db"))
    assert aj.alerts_block(db) is None                 # нет рассчитанных результатов
    day = (NOW - timedelta(days=1)).date().isoformat()
    _settled_day(db, day)
    now = datetime.fromisoformat(f"{day}T23:00:00+00:00") + timedelta(hours=7)
    block = aj.alerts_block(db, now=now)
    assert f"Итоги дня {day}" in block
    assert "NHL: 1/2" in block and "NBA: 1/1" in block and "Итого: 2/3" in block
    assert "+0.5% банка" in block                      # 100₽ профита / 20 000 банк
    assert "*За 7 дней:* 2/3" in block and "ROI +33.3%" in block
    assert "value-контур: 3 сов." in block and "заход 66.7%" in block
    # блок встаёт перед правилами риска
    text = daily_alerts.render([], journal_block=block)
    assert text.index(f"Итоги дня {day}") < text.index("Правила риск-менеджмента")


def test_daily_alerts_no_value_with_journal_block(tmp_path):
    from footy import daily_alerts
    db = aj.connect(str(tmp_path / "da.db"))
    day = (NOW - timedelta(days=1)).date().isoformat()
    _settled_day(db, day)
    now = datetime.fromisoformat(f"{day}T23:00:00+00:00") + timedelta(hours=7)
    sent = []
    n = daily_alerts.send_daily_picks(db, lambda c, t: sent.append(t), [42], now=now)
    assert n == 0 and len(sent) == 1
    assert "Сегодня валуев нет" in sent[0] and f"Итоги дня {day}" in sent[0]
    # with_journal=False — блок не собирается
    sent.clear()
    daily_alerts.send_daily_picks(db, lambda c, t: sent.append(t), [42], now=now,
                                  with_journal=False)
    assert "Итоги дня" not in sent[0]


def test_daily_alerts_journal_failure_does_not_break_send(tmp_path, monkeypatch):
    from footy import daily_alerts

    def boom(*a, **kw):
        raise RuntimeError("journal down")

    monkeypatch.setattr(aj, "alerts_block", boom)
    db = aj.connect(str(tmp_path / "da.db"))
    sent = []
    daily_alerts.send_daily_picks(db, lambda c, t: sent.append(t), [42], now=NOW)
    assert len(sent) == 1 and "Сегодня валуев нет" in sent[0]


def test_cli_daily_alerts_journal_flag(tmp_path, capsys):
    day = (NOW - timedelta(days=1)).date().isoformat()
    db = aj.connect(str(tmp_path / "cli-da.db"))
    _settled_day(db, day)
    db.close()
    path = str(tmp_path / "cli-da.db")
    rc = cli.main(["daily-alerts", "--dry-run", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "Сегодня валуев нет" in out and f"Итоги дня {day}" in out
    rc = cli.main(["daily-alerts", "--dry-run", "--no-journal", "--db", path])
    out = capsys.readouterr().out
    assert rc == 0 and "Итоги дня" not in out


def test_cli_tips_journal(tmp_path, capsys):
    db = aj.connect(str(tmp_path / "cli.db"))
    picks.add_pick(db, source="footy", home="Real Madrid", away="Barcelona",
                   kickoff=KO.isoformat(), bet="ТБ 2.5", prob=0.6, price=1.95, status="VALUE")
    db.close()
    rc = cli.main(["tips-journal", "--db", str(tmp_path / "cli.db"), "--days", "30"])
    out = capsys.readouterr().out
    assert rc == 0 and "ЖУРНАЛ СОВЕТОВ И ПЕСОЧНИЦЫ" in out
    assert "Real Madrid — Barcelona" in out and "Песочница" in out

    rc = cli.main(["sandbox", "journal", "--db", str(tmp_path / "cli.db"), "--json"])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and rep["tips_total"] == 1
    assert rep["tips_by_source"]["footy"]["n"] == 1
