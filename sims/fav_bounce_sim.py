"""Симуляция прематч-стратегии «отскок фаворита» + финальная проверка
когорта vs контроль (ТЗ 18.12, две итерации).

Когорта: фаворит (прематч-линия Pinnacle/Shin: выше fair = ниже кэф)
в предыдущем матче за 1–3 дня до текущего проиграл с разницей 2+ голов.
Контроль: фаворит в норме (выиграл или проиграл ≤ 1 в том же окне).
Ставка в обеих группах — фора андердога +1.5 по прематч-кэфу Пари
(nhl_lines market='spreads', point='1.5'; team_totals с 1.5 — это ИТБ,
не фора, не используется). Выигрыш: разница фаворит−андердог ≤ 1
по финальному счёту (вкл. ОТ/буллиты).

Финальный вердикт по ТЗ: если кэф когорты НЕ ниже контроля — рынок уже
заложил «отскок» в цену, стратегия мертва; если заметно ниже (Δ≥0.05)
при сопоставимом winrate — намёк на edge, но со значимостью по n.

Только чтение footy.db (mode=ro), 0 запросов к API, ничего не ставит.
В nhl_results НЕТ колонки date — даты из nhl_snapshots.start, DISTINCT
по game_id (наивный join фан-аутит снимки).
"""
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

DB = sys.argv[1] if len(sys.argv) > 1 else "predictor/footy.db"
NOTABLE_GAP = 0.05       # «заметно ниже»: разница средних кэфов ≥ 0.05
WR_CLOSE = 0.10          # «равный winrate»: |Δwinrate| ≤ 10 п.п.
MIN_N = 30               # порог значимости по ТЗ


def ro(db):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def dt(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def main():
    db = ro(DB)
    games = db.execute(
        "SELECT r.game_id, r.hg, r.ag, s.home, s.away, s.start, "
        "(SELECT MAX(id) FROM nhl_snapshots x WHERE x.game_id=r.game_id "
        " AND x.taken_at < s.start) AS sid "
        "FROM nhl_results r JOIN nhl_snapshots s ON s.game_id=r.game_id "
        "GROUP BY r.game_id").fetchall()
    n30 = sum(1 for g in games if dt(g["start"]) >=
              datetime(2026, 11, 18, tzinfo=timezone.utc))
    teams = db.execute("SELECT COUNT(DISTINCT team) FROM nhl_team_form").fetchone()[0]
    print("=== ШАГ 1: аудит данных ===")
    print(f"матчей в nhl_results: {len(games)}; за последние 30 дней "
          f"(start >= 2026-11-18, DISTINCT по game_id): {n30}")
    print(f"команд в nhl_team_form: {teams} (строки только с 17.12 13:59 UTC)")
    if n30 < 50:
        print("НЕДОСТАТОЧНО ДАННЫХ для статистически значимого вывода (< 50 матчей).")

    hist = {}
    for g in games:
        for side, team in (("home", g["home"]), ("away", g["away"])):
            hist.setdefault(team, []).append(
                {"start": dt(g["start"]), "gf": g["hg"] if side == "home" else g["ag"],
                 "ga": g["ag"] if side == "home" else g["hg"]})
    for v in hist.values():
        v.sort(key=lambda x: x["start"])

    groups = {"cohort": [], "control": []}
    no_prev, no_line = 0, 0
    for g in games:
        if not g["sid"]:
            continue
        ml = {m["side"]: m["fair"] for m in db.execute(
            "SELECT side, fair FROM nhl_lines WHERE snapshot_id=? AND market='ml'",
            (g["sid"],))}
        if "home" not in ml or "away" not in ml:
            continue
        fav = "home" if ml["home"] >= ml["away"] else "away"
        und = "away" if fav == "home" else "home"
        fav_team = g["home"] if fav == "home" else g["away"]
        und_team = g["home"] if und == "home" else g["away"]
        start = dt(g["start"])
        prev = [p for p in hist.get(fav_team, [])
                if start - timedelta(days=3) <= p["start"] <= start - timedelta(days=1)]
        if not prev:
            no_prev += 1
            continue
        p = prev[-1]
        margin_against = p["ga"] - p["gf"]
        grp = "cohort" if margin_against >= 2 else "control"
        line = db.execute(
            "SELECT ru FROM nhl_lines WHERE snapshot_id=? AND market='spreads' "
            "AND side=? AND point='1.5'", (g["sid"], und)).fetchone()
        if not line or not line["ru"]:
            no_line += 1
            continue
        fav_g, und_g = (g["hg"], g["ag"]) if fav == "home" else (g["ag"], g["hg"])
        win = 1 if (fav_g - und_g) <= 1 else 0
        groups[grp].append({"match": f"{g['home']} — {g['away']}", "dog": und_team,
                            "price": line["ru"], "win": win,
                            "prev_margin": margin_against})

    def agg(rs):
        if not rs:
            return None
        return {"n": len(rs),
                "price": sum(x["price"] for x in rs) / len(rs),
                "winrate": sum(x["win"] for x in rs) / len(rs),
                "ev_fact": sum(x["win"] * x["price"] - 1 for x in rs) / len(rs)}

    k, c = agg(groups["cohort"]), agg(groups["control"])
    print(f"\n=== ШАГИ 2–4: когорта vs контроль (без предыдущего матча за 1–3 дня: "
          f"{no_prev}; без кэфа Пари +1.5: {no_line}) ===")
    print(f"{'группа':<34}{'n':>4}{'ср.кэф':>8}{'winrate':>9}{'EV_fact':>9}")
    for name, a in (("когорта: фаворит проиграл 2+", k),
                    ("контроль: фаворит в норме", c)):
        if a is None:
            print(f"{name:<34}{'0':>4}{'—':>8}{'—':>9}{'—':>9}")
        else:
            print(f"{name:<34}{a['n']:>4}{a['price']:>8.3f}"
                  f"{a['winrate'] * 100:>8.1f}%{a['ev_fact'] * 100:>8.1f}%")
    for grp, title in (("cohort", "когорта"), ("control", "контроль")):
        for x in groups[grp]:
            print(f"  [{title}] {x['match']}: андердог {x['dog']} @{x['price']:.2f}, "
                  f"пред. матч фаворита: разница против {x['prev_margin']:+d}, "
                  f"покрытие={'да' if x['win'] else 'нет'}")

    print("\n=== ШАГ 5–6: вердикт по сравнению кэфов ===")
    if k is None or c is None:
        print("НЕДОСТАТОЧНО ДАННЫХ: одна из групп пуста — сравнение невозможно.")
        return
    gap = c["price"] - k["price"]
    print(f"средний кэф когорты {k['price']:.3f} vs контроля {c['price']:.3f} "
          f"(Δ = контроль − когорта = {gap:+.3f}); winrate {k['winrate'] * 100:.1f}% "
          f"vs {c['winrate'] * 100:.1f}%")
    if gap <= 0:
        print("СТРАТЕГИЯ МЕРТВА: кэф когорты НЕ ниже контроля — рынок уже "
              "заложил «отскок фаворита» в цену форы андердога; edge нет.")
    elif gap >= NOTABLE_GAP and abs(k["winrate"] - c["winrate"]) <= WR_CLOSE:
        print(f"НАМЁК НА EDGE: кэф когорты ниже на {gap:.3f} при сопоставимом "
              f"winrate — рынок недооценивает андердога когорты.")
    elif gap >= NOTABLE_GAP:
        print(f"НЕОДНОЗНАЧНО: кэф когорты ниже на {gap:.3f}, но winrate различается "
              f"({k['winrate'] * 100:.1f}% vs {c['winrate'] * 100:.1f}%) — разница "
              f"цен может быть оправдана разной вероятностью покрытия.")
    else:
        print(f"РАЗНИЦА МАЛА (Δ={gap:+.3f} < {NOTABLE_GAP}): evidence edge нет; "
              f"стратегия не доказана.")
    if k["n"] < MIN_N or c["n"] < MIN_N:
        print(f"ЗНАЧИМОСТЬ: n когорты={k['n']}, контроля={c['n']} (< {MIN_N}) — "
              f"любой вывод о edge статистически не значим (winrate на таком n — "
              f"шум; доверительный интервал покрывает и 0, и +30%). Ставить нельзя; "
              f"пересчёт после накопления истории evening-settle.")


if __name__ == "__main__":
    main()
