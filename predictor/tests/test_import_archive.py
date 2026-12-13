from footy import import_archive as ia

FIXTURE = """\
📅 Ставки на 18.10
матчей с линией: 19 · время МСК

✅ СОВЕТУЮ
1️⃣ 16:00 Angers SCO — Olympique de Marseille
      👉 П2 Olympique de Marseille @ 2.12
      шанс 48% (модель 57% · Elo 50%) · брать не ниже 2.10

☀️ Доброе утро!

Итоги вчерашних ставок
✅ Angers SCO — Olympique de Marseille (2:5): П2 (Olympique de Marseille) @ 2.12
❌ 🔔 RC Deportivo La Coruña — Levante UD (1:1): ТБ 2.5 @ 1.92 [низкая]
⏳ 🔔 Manchester City FC — Ipswich Town FC: Обе забьют — да @ 1.72 [низкая]
❌ Экспресс «Надёжный экспресс (кэф ~2)» @ 2.00: ❌ П1 (Juventus FC), ✅ 12
✅ Экспресс «Экспресс (кэф ~5)» @ 5.02: ✅ Обе забьют: да, ✅ ТБ 2.5

📒 Архив за вчера
Мои советы: 6 из 8
✅ Штутгарт — Боруссия М: ИТБ2 (0.5) @ 1.47 [LEAN]
❌ Алавес — Малага: П1 @ 1.7 [LEAN]
Твои ставки (ноги): 6 из 10
✅ Эдмонтон — Каролина: ТБ 5.5 @ 1.55
↩️ Коламбус — Вегас: Фора Вегас +0 @ 1.7
"""


def test_parse_settled_express_probs_and_sport():
    recs = ia.parse(FIXTURE)
    by_bet = {r.bet: r for r in recs}
    # одинары рассчитанные: победа/поражение/в ожидании
    win = by_bet["П2 (Olympique de Marseille)"]
    assert win.result == 1.0 and win.price == 2.12 and abs(win.prob - 0.48) < 1e-9
    loss = by_bet["ТБ 2.5"]
    assert loss.result == 0.0 and loss.status == "низкая"
    pend = by_bet["Обе забьют — да"]
    assert pend.result is None
    # экспрессы: один проигранный, один выигранный
    ex = [r for r in recs if r.bet.startswith("Экспресс")]
    assert sorted(r.result for r in ex) == [0.0, 1.0]
    assert all(r.status == "COMBO" for r in ex)
    # секции архива: советы footy, ноги пользователя; НХЛ по названиям клубов
    lean = by_bet["ИТБ2 (0.5)"]
    assert lean.source == "footy" and lean.status == "LEAN"
    nhl = by_bet["ТБ 5.5"]
    assert nhl.source == "user" and nhl.sport == "hockey"
    push = by_bet["Фора Вегас +0"]
    assert push.result == 0.5
    # даты по якорю
    assert win.day == 18


def test_to_db_inserts_and_grades(tmp_path):
    from footy import picks
    db = picks.connect(str(tmp_path / "t.db"))
    added, graded = ia.to_db(db, ia.parse(FIXTURE))
    assert added == len(ia.parse(FIXTURE))
    assert graded == sum(1 for r in ia.parse(FIXTURE) if r.result is not None)
    n = db.execute("SELECT COUNT(*) FROM picks WHERE note LIKE 'tg-import%'").fetchone()[0]
    assert n == added
    # повторный влив не дублирует
    added2, _ = ia.to_db(db, ia.parse(FIXTURE))
    assert added2 == 0


def test_cli_parser_import_archive():
    from footy.cli import build_parser
    a = build_parser().parse_args(["import-archive", "x.txt", "--dry-run"])
    assert a.dry_run and a.file == "x.txt"


NOV = """\
🏒 Перед матчем: Каролина — Чикаго Блэкхокс (через 39 мин)
🥅 Pyotr Kochetkov (прогноз) · Spencer Knight (прогноз) — не все подтверждены
• бот: Chicago Blackhawks ИТБ 2 (осн. время)
   Пари 2.35 (было 2.30) · шанс 45% · +6.4% → ✅ ставь

☀️ Доброе утро!

📒 Архив за вчера
Мои советы: 6 из 18 (ждали ~10.1 по моим %)
✅ Айлендерс — Каролина: Carolina Hurricanes не проиграет (осн. время) @ 1.35 · 73% [PLAY]
↩️ Каролина — Чикаго Блэкхокс: Chicago Blackhawks ИТБ 2 (осн. время) @ 2.1 · 49% [VALUE]
✅ Айлендерс — Каролина: Carolina Hurricanes ИТБ 4 (осн. время) @ 2.9 · 36% [VALUE]
⏳ Экспресс «Надёжный экспресс (кэф ~2)» @ 2.00: ✅ 1X, ⏳ Обе забьют: да
✅ Экспресс «Экспресс (кэф ~3)» @ 3.04: ✅ П1 (Everton FC), ✅ ТБ 2.5
"""


def test_november_formats_inline_prob_prematch_and_pending_express():
    recs = ia.parse(NOV)
    by_bet = {r.bet: r for r in recs}
    # предматчевый совет: без итога, со шансом и вердиктом
    pre = next(r for r in recs if "предматч" in r.note)
    assert pre.result is None and pre.status == "VALUE"
    assert abs(pre.prob - 0.45) < 1e-9 and pre.price == 2.35
    assert pre.sport == "hockey" and "предматч" in pre.note
    # архив ноября: вероятность и статус прямо в строке
    play = by_bet["Carolina Hurricanes не проиграет (осн. время)"]
    assert play.result == 1.0 and play.status == "PLAY" and abs(play.prob - 0.73) < 1e-9
    loss = by_bet["Carolina Hurricanes ИТБ 4 (осн. время)"]
    assert loss.result == 1.0 and abs(loss.prob - 0.36) < 1e-9
    # экспрессы: выигранный и в ожидании
    ex = [r for r in recs if r.bet.startswith("Экспресс")]
    assert sorted((r.bet, r.result) for r in ex) == [
        ("Экспресс «Надёжный экспресс (кэф ~2)»", None),
        ("Экспресс «Экспресс (кэф ~3)»", 1.0)]


def test_prematch_and_archive_merge_into_one_row(tmp_path):
    from footy import picks
    db = picks.connect(str(tmp_path / "t.db"))
    added, graded = ia.to_db(db, ia.parse(NOV))
    row = db.execute("SELECT COUNT(*) FROM picks WHERE bet LIKE 'Chicago Blackhawks ИТБ 2%'").fetchone()
    assert row[0] == 1            # предматч + архив = одна запись
    n = db.execute("SELECT result, prob, price, status FROM picks WHERE bet LIKE 'Chicago Blackhawks ИТБ 2%'").fetchone()
    assert n["result"] == 0.5 and n["prob"] == 0.45 and n["price"] == 2.35 and n["status"] == "VALUE"
