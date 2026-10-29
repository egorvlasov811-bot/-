"""Ежедневный разбор ставок (утренняя рассылка и /review).

  1. Калибровка — заявленный шанс против факта (советы бота, твои ставки, лаборатория).
  2. Аудит — ROI по сегментам «рынок × шанс» по цене, по которой ставили.
  3. Объяснительная — почему не зашла каждая вчерашняя ставка: счёт/карточки/
     угловые против линии и что это было — дисперсия, плохая цена или ошибка оценки.
  4. Работа над ошибками — сегменты, которые стабильно сливают (n ≥ BLOCK_MIN_N,
     ROI ≤ BLOCK_ROI и заходят хуже обещанного), бот перестаёт советовать сам:
     settings.blocked_segments (карточки их не показывают); вернувшиеся в плюс —
     снова разрешены. Все изменения пишутся в сообщение.
  5. Лимиты — по истории разрешённых ставок моделируем серии и берём долю банка,
     при которой просадка в 95% случаев не больше MAX_DD; от неё — сумма ставки и
     дневной лимит (если задан /bankroll; с /bankroll ... auto — лимит ставится сам).
"""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from . import picks

WINDOW_D = 30
BUCKETS = ((0.40, 0.55, "40–55%"), (0.55, 0.65, "55–65%"), (0.65, 0.75, "65–75%"),
           (0.75, 0.95, "75%+"))
BLOCK_MIN_N = 25
BLOCK_ROI = -0.10
BLOCK_GAP = -0.05          # заходит хуже обещанного хотя бы на 5 п.п.
UNBLOCK_ROI = 0.0
MAX_DD = 0.25              # допустимая просадка банка (95-й перцентиль)
FRACTIONS = (0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05)
SIMS, SERIES = 2000, 150
MARKET_RU = {"outcome": "исходы", "goals": "тоталы", "btts": "обе забьют", "team": "инд. тоталы",
             "handicap": "форы", "cards": "Ж/К", "corners": "угловые", "combo": "комбо"}


def _bucket(p: Optional[float]) -> Optional[str]:
    if p is None:
        return None
    for lo, hi, name in BUCKETS:
        if lo <= p < hi:
            return name
    return None


def _ret(r) -> float:
    """Возврат на 1 поставленный: кэф при выигрыше, 1 при возврате, 0 при проигрыше."""
    x = r["result"]
    return r["price"] if x == 1 else 1.0 if x == 0.5 else 0.0


def _settled(db, since: str, sources: Sequence[str]) -> list:
    q = ",".join("?" * len(sources))
    return [r for r in db.execute(
        f"SELECT * FROM picks WHERE source IN ({q}) AND result IS NOT NULL AND result >= 0 "
        "AND substr(kickoff,1,10) >= ?", (*sources, since))]


# ------------------------------------------------------------------ 1. калибровка
def calibration(rows) -> List[Tuple[str, int, float, float]]:
    out = []
    for lo, hi, name in BUCKETS:
        # возвраты (целые линии) — вне калибровки: шанс у них без учёта возврата
        rs = [r for r in rows if r["prob"] is not None and lo <= r["prob"] < hi
              and r["result"] != 0.5]
        if rs:
            out.append((name, len(rs), sum(r["prob"] for r in rs) / len(rs),
                        sum(1.0 if r["result"] == 1 else 0.0 for r in rs) / len(rs)))
    return out


# ------------------------------------------------------------------ 2. аудит
def segments(rows) -> Dict[str, dict]:
    """{"cards|55–65%": {n, roi, exp, act}} по одинарам с кэфом и шансом."""
    seg: Dict[str, list] = {}
    for r in rows:
        b = _bucket(r["prob"])
        if b and r["price"] and r["status"] != "COMBO":
            seg.setdefault(f"{r['grp']}|{b}", []).append(r)
    out = {}
    for k, rs in seg.items():
        n = len(rs)
        dec = [r for r in rs if r["result"] != 0.5] or rs
        out[k] = {"n": n, "roi": sum(_ret(r) for r in rs) / n - 1,
                  "exp": sum(r["prob"] for r in dec) / len(dec),
                  "act": sum(1.0 if r["result"] == 1 else 0.0 for r in dec) / len(dec)}
    return out


def _seg_name(k: str) -> str:
    g, b = k.split("|")
    return f"{MARKET_RU.get(g, g)} {b}"


# ------------------------------------------------------------------ 3. объяснительная
def explain(r, st: Optional[dict]) -> str:
    """Почему не зашла: что было в матче и к какому типу проигрыша это относится."""
    from .coupon import CouponError, parse_bet
    bet = r["bet"]
    facts = ""
    if st and st.get("hg") is not None:
        hg, ag = st["hg"], st["ag"]
        facts = f"счёт {hg}:{ag}"
        if r["grp"] == "cards" and st.get("yc") is not None:
            facts += f", жёлтых {st['yc']}" + (f" (Pinnacle ждал {st['cards_mean']:.1f})"
                                               if st.get("cards_mean") else "")
        if r["grp"] == "corners" and st.get("corners") is not None:
            facts += f", угловых {st['corners']}"
        if r["grp"] in ("goals", "team"):
            try:
                legs = parse_bet(bet, {"home": r["home"], "away": r["away"]})
                if legs and legs[0].score is not None:
                    facts += f" (всего голов {hg + ag})"
            except CouponError:
                pass
    p, price = r["prob"], r["price"]
    why = ""
    if p and price:
        ev = p * price - 1
        if ev < -0.03:
            why = f"брали ниже честной цены ({ev * 100:+.0f}%) — проигрыш ожидаемый в долгую"
        elif p >= 0.65:
            why = f"дисперсия: при {p * 100:.0f}% такие ставки проигрывают ~{(1 - p) * 100:.0f} раз из 100"
        elif p < 0.5:
            why = f"рискованная ставка: шанс {p * 100:.0f}% — чаще проигрывает, чем заходит"
        else:
            why = f"в пределах нормы: шанс {p * 100:.0f}%"
    return "; ".join(x for x in (facts, why) if x)


def _stats_for(db, r) -> Optional[dict]:
    from .coupon import team_score
    day = (r["kickoff"] or "")[:10]
    best, best_s = None, 0.0
    for m in db.execute("SELECT * FROM match_stats WHERE day BETWEEN date(?, '-1 day') AND "
                        "date(?, '+1 day')", (day, day)):
        s = min(team_score(r["home"], m["home"]), team_score(r["away"], m["away"]))
        if s > best_s:
            best, best_s = dict(m), s
    return best if best_s >= 0.6 else None


# ------------------------------------------------------------------ 4. работа над ошибками
def blocked(db) -> Dict[str, dict]:
    r = db.execute("SELECT v FROM settings WHERE k='blocked_segments'").fetchone()
    try:
        return json.loads(r["v"]) if r and r["v"] else {}
    except ValueError:
        return {}


def _save_blocked(db, b: Dict[str, dict]) -> None:
    db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('blocked_segments', ?)",
               (json.dumps(b, ensure_ascii=False),))
    db.commit()


def tune(db, seg: Dict[str, dict], today: str) -> List[str]:
    """Блокирует стабильно сливающие сегменты и снимает блок с выправившихся."""
    b = blocked(db)
    changes = []
    from .theory import shrink, shrink_roi
    for k, s in seg.items():
        # малые выборки тянем к ожиданию (байес): блок — только если и после сжатия плохо
        bad = s["n"] >= BLOCK_MIN_N and shrink_roi(s["roi"], s["n"]) <= BLOCK_ROI \
            and shrink(s["act"], s["exp"], s["n"]) - s["exp"] <= BLOCK_GAP
        if bad and k not in b:
            b[k] = {"since": today, "n": s["n"], "roi": round(s["roi"], 3)}
            changes.append(f"⛔ перестаю советовать: {_seg_name(k)} — {s['n']} ставок, ROI "
                           f"{s['roi'] * 100:+.0f}%, заходят {s['act'] * 100:.0f}% при обещанных "
                           f"{s['exp'] * 100:.0f}%")
        elif k in b and s["roi"] >= UNBLOCK_ROI and s["act"] >= s["exp"] - 0.02:
            b.pop(k)
            changes.append(f"✅ снова советую: {_seg_name(k)} — выправился (ROI {s['roi'] * 100:+.0f}%)")
    if changes:
        _save_blocked(db, b)
    return changes


def is_blocked(db, grp: str, prob: float) -> bool:
    b = _bucket(prob)
    return bool(b) and f"{grp}|{b}" in blocked(db)


# ------------------------------------------------------------------ 5. лимиты
def get_bankroll(db) -> Tuple[Optional[float], bool]:
    r = db.execute("SELECT v FROM settings WHERE k='bankroll'").fetchone()
    if not r or not r["v"]:
        return None, False
    v = json.loads(r["v"])
    return v.get("amount"), bool(v.get("auto"))


def set_bankroll(db, amount: Optional[float], auto: bool = False) -> None:
    db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES ('bankroll', ?)",
               (json.dumps({"amount": amount, "auto": auto}) if amount else "",))
    db.commit()


def safe_fraction(rets: Sequence[float], seed: int = 7) -> Tuple[float, float]:
    """(доля банка на ставку, 95-й перцентиль просадки при ней) по бутстрепу истории."""
    if len(rets) < 20:
        return 0.01, float("nan")
    rnd = random.Random(seed)
    best, best_dd = FRACTIONS[0], 0.0
    for f in FRACTIONS:
        dds = []
        for _ in range(SIMS):
            bank = peak = 1.0
            worst = 0.0
            for _ in range(SERIES):
                bank += bank * f * (rnd.choice(rets) - 1)
                peak = max(peak, bank)
                worst = max(worst, 1 - bank / peak)
            dds.append(worst)
        dds.sort()
        dd95 = dds[int(0.95 * len(dds))]
        if dd95 > MAX_DD:
            break
        best, best_dd = f, dd95
    return best, best_dd


# ------------------------------------------------------------------ сообщение
def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def run(db, now: Optional[datetime] = None) -> str:
    """Текст разбора (HTML); заодно правит блок-лист и, если разрешено, дневной лимит."""
    now = now or datetime.now(timezone.utc)
    msk = now.astimezone(picks.MSK).date()
    yday = (msk - timedelta(days=1)).isoformat()
    since = (msk - timedelta(days=WINDOW_D)).isoformat()
    esc = picks._esc
    out = ["🧠 <b>Разбор ставок</b> " + f"<i>(за {WINDOW_D} дней, по цене на момент ставки)</i>"]

    # 1. калибровка
    advice = _settled(db, since, ("footy",))
    mine = _settled(db, since, ("user",))
    out.append("")
    out.append("<b>Калибровка</b> — обещали → было")
    for title, rows in (("советы", advice), ("твои ноги", mine)):
        cal = [c for c in calibration(rows) if c[1] >= 5]
        if cal:
            out.append(f"{title}: " + " · ".join(
                f"{name} {_pct(e)}→{_pct(a)}{' ⚠️' if a - e <= -0.08 and n >= 15 else ''} ({n})"
                for name, n, e, a in cal))

    # 2. аудит
    seg = segments(advice)
    good = sorted((kv for kv in seg.items() if kv[1]["n"] >= 10), key=lambda kv: -kv[1]["roi"])
    if good:
        out += ["", "<b>Аудит</b> (сегменты от 10 ставок)"]
        for k, s in [kv for kv in good if kv[1]["roi"] > 0][:3]:
            out.append(f"👍 {esc(_seg_name(k))}: {s['n']} ставок, ROI {s['roi'] * 100:+.0f}%, "
                       f"заходят {_pct(s['act'])} (обещали {_pct(s['exp'])})")
        for k, s in [kv for kv in good if kv[1]["roi"] < 0][-3:]:
            out.append(f"👎 {esc(_seg_name(k))}: {s['n']} ставок, ROI {s['roi'] * 100:+.0f}%, "
                       f"заходят {_pct(s['act'])} (обещали {_pct(s['exp'])})")

    # 3. объяснительная
    day = [r for r in db.execute(
        "SELECT * FROM picks WHERE source IN ('footy','user') AND result IS NOT NULL "
        "AND result >= 0 AND substr(kickoff,1,10) = ? ORDER BY source, kickoff", (yday,))]
    # объясняем то, что советовал СТАВИТЬ (VALUE/МОЖНО), и твои ставки; LEAN — «ждём
    # цену», комбо — с 25.10 под вопросом: по ним только счёт
    real = [r for r in day if r["source"] == "user" or r["status"] in ("VALUE", "PLAY")]
    lost = [r for r in real if r["result"] == 0]
    rest = [r for r in day if r not in real]
    if real:
        won = sum(1 for r in real if r["result"] == 1)
        out += ["", f"<b>Вчера</b>: советы «ставь» и твои ставки — {won} из {len(real)}"
                + (f"; LEAN/комбо — {sum(1 for r in rest if r['result'] == 1)} из {len(rest)}"
                   if rest else "")]
    if lost:
        out.append(f"<b>Почему не зашло</b> ({len(lost)})")
        for r in lost[:12]:
            who = "мой" if r["source"] == "footy" else "твоя"
            out.append(f"❌ {who}: {esc(picks.ru(r['home']))} — {esc(picks.ru(r['away']))}: "
                       f"{esc(r['bet'])}" + (f" @ {r['price']:g}" if r["price"] else ""))
            why = explain(r, _stats_for(db, r))
            if why:
                out.append(f"   <i>{esc(why)}</i>")

    # 4. работа над ошибками
    changes = tune(db, seg, msk.isoformat())
    b = blocked(db)
    out += ["", "<b>Работа над ошибками</b>"]
    out += [esc(c) for c in changes] or ["правила не менял — ни один сегмент не вышел за пороги"]
    if b:
        out.append("сейчас не советую: " + ", ".join(esc(_seg_name(k)) for k in b))

    # 4б. теории: CLV, серии, перекос конторы, сигнал «Пари отстала»
    out += theory_lines(db, advice, since)

    # 5. лимиты
    ok = [r for r in advice if r["price"] and r["prob"] and r["status"] != "COMBO"
          and not is_blocked(db, r["grp"], r["prob"]) and r["prob"] * r["price"] >= 0.98]
    f, dd = safe_fraction([_ret(r) for r in ok])
    bank, auto = get_bankroll(db)
    out += ["", "<b>Лимиты</b>"]
    if dd == dd:      # не NaN — хватило истории
        out.append(f"по {len(ok)} ставкам «по цене Пари в пределах маржи»: безопасно {f * 100:.1f}% банка "
                   f"на ставку — тогда просадка за {SERIES} ставок в 95% случаев не больше {dd * 100:.0f}%")
    else:
        out.append(f"истории мало ({len(ok)} ставок) — пока 1% банка на ставку")
    if bank:
        stake = round(bank * f / 10) * 10 or 10
        limit = round(bank * min(0.1, 4 * f) / 10) * 10
        out.append(f"банк {bank:g}₽ → ставка ~{stake:g}₽, дневной лимит проигрыша {limit:g}₽")
        if auto:
            picks.set_limit(db, limit)
            out.append("<i>лимит выставлен сам (/bankroll … auto)</i>")
    else:
        out.append("задай банк: <code>/bankroll 3000</code> (или <code>/bankroll 3000 auto</code> — "
                   "дневной лимит буду ставить сам)")
    return "\n".join(out)


def theory_lines(db, advice, since: str) -> List[str]:
    from . import theory as th
    esc = picks._esc
    out = ["", "<b>Теории</b>"]
    c = th.clv([r for r in advice if "close_price" in r.keys()])
    if c and c["n"] >= 5:
        out.append(f"CLV по Пари: брали в среднем на {c['mean'] * 100:+.1f}% к кэфу перед стартом, "
                   f"лучше закрытия в {c['beat'] * 100:.0f}% ({c['n']} ставок)"
                   + (" — цену берём правильно" if c["mean"] > 0.005 else
                      " — ставим раньше, чем стоило бы: кэф к старту растёт" if c["mean"] < -0.005 else ""))
    else:
        out.append("CLV: копится (кэф Пари перед стартом пишет проверка составов)")
    real = sorted((r for r in advice if r["status"] in ("VALUE", "PLAY") and r["prob"]),
                  key=lambda r: r["kickoff"])
    if len(real) >= 10:
        cur = th.current_streak([r["result"] for r in real])
        st = th.streaks([r["prob"] for r in real], cur)
        line = (f"серии: на {st['n']} ставках «ставь» обычно бывает до {st['median']} проигрышей "
                f"подряд, редко до {st['p95']}")
        if cur:
            line += f"; сейчас {cur} подряд"
            if st["p_current"] < 0.05:
                line += " — <b>необычно</b>, проверь, не сломалось ли что-то (линия, составы)"
            else:
                line += " — в пределах нормы, правила не меняем"
        out.append(line)
    rows = [r for r in db.execute(
        "SELECT * FROM picks WHERE source IN ('footy','paper','sandbox') AND result IN (0,0.5,1) "
        "AND price IS NOT NULL AND prob IS NOT NULL AND substr(kickoff,1,10) >= ?", (since,))]
    sh = th.shading(rows)
    if sh:
        out.append("где Пари режет: " + " · ".join(
            f"{esc(k)} {m * 100:.1f}%" for k, n, m, a, e in sh) + " <i>(меньше — выгоднее)</i>")
    sg = th.signals(db)
    if sg:
        out.append(f"сигнал «Пари отстала»: {sg['n']} ставок, ROI {sg['roi'] * 100:+.0f}%, "
                   f"заходят {_pct(sg['act'])} (обещали {_pct(sg['exp'])})")
    return out
