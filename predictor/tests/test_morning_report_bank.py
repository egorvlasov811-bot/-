"""💰 Банк в отчёте (спека 21.12): балансы sb_accounts + pnl от старта
(колонки pnl_pct в таблице нет), balance<5000 → ⚠️ низкий баланс.
Только отображение — расчёт ставок не трогается. Блок общий для
morning_report и вечернего settle-вывода."""
from datetime import datetime, timezone

import pytest

from footy import advice_journal as aj, sandbox, settle_loop

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
DAY = "2026-12-20"


def _db(tmp_path):
    db = aj.connect(str(tmp_path / "bank.db"))
    db.executescript(sandbox.SCHEMA)
    return db


def _account(db, uid, name, balance):
    db.execute("INSERT INTO sb_accounts (uid, name, balance, created) "
               "VALUES (?,?,?,?)", (uid, name, balance, NOW.isoformat()))


def test_bank_block_low_balance_and_pnl(tmp_path):
    db = _db(tmp_path)
    _account(db, 1, "🧪 Ровно 5000", 5000.0)
    _account(db, 2, "🧪 Низкий", 4000.0)
    _account(db, 3, "🧪 Плюс", 12000.0)
    db.commit()
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    text = settle_loop.render_report(rep)
    assert "💰 Банк" in text
    assert "⚠️ низкий баланс" in text
    by = {b["name"]: b for b in rep["bank"]}
    assert by["🧪 Плюс"]["pnl_pct"] == pytest.approx(20.0)
    assert by["🧪 Ровно 5000"]["pnl_pct"] == pytest.approx(-50.0)
    assert by["🧪 Ровно 5000"]["low"] is False   # 5000 не <5000
    assert by["🧪 Низкий"]["low"] is True
    assert "🧪 Плюс: 12000₽ (+20.0%)" in text
    # вечерний отчёт несёт тот же блок
    ev = settle_loop.evening_settle(db, date=DAY, now=NOW)
    assert "💰 Банк" in "\n".join(settle_loop.render_extras(ev))
    db.close()


def test_no_accounts_no_block(tmp_path):
    db = _db(tmp_path)
    rep = settle_loop.morning_report(db, date=DAY, now=NOW)
    assert rep["bank"] == []
    assert "💰 Банк" not in settle_loop.render_report(rep)
    db.close()
