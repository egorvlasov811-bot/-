"""Симуляция лайв-стратегии «догон после первого гола» (ТЗ 18.12).

Если фаворит (по прематч-линии Pinnacle/Shin: выше fair = ниже кэф) забивает
первым — ставка на фору андердога +1.5 по лайв-кэфу. Только чтение footy.db
(mode=ro), 0 запросов к API, ничего не ставит.

Эвристики ТЗ там, где данных нет (помечаются в выводе):
  * первый гол: периодные голы hp1..ap3 есть только у части матчей; если их
    нет — «фаворит выиграл → забил первым с вероятностью 0.6» (вес 0.6);
    если в первом результативном периоде забили оба — порядок неизвестен,
    вес 0.5; андердог забил первым подтверждённо — матч исключается;
  * лайв-кэф: прематч-кэф андердога +1.5 (Пари, иначе best) × 1.3;
  * λ Пуассона: ТЗ предлагает shots_for/60×60 — это БРОСКИ, не голы
    (λ≈30 → P(2+)≈1 → фиктивный EV≈+30%). Используем λ = средние фактические
    голы команды из nhl_results (fallback — среднее по лиге); вариант ТЗ
    печатается отдельно как отвергнутый.

Выигрыш форы +1.5 по финальному счёту (вкл. ОТ/буллиты): разница
фаворит−андердог ≤ 1. EV_spec = P(андердог 2+)·кэф−1 (модель ТЗ),
EV_fact = выигрыш·кэф−1 (факт по счёту). Агрегация взвешена весом
уверенности «первый гол фаворита».
"""
import math
import sqlite3
import sys
from collections import defaultdict

DB = sys.argv[1] if len(sys.argv) > 1 else "predictor/footy.db"
LIVE_MULT = 1.3          # эвристика ТЗ: рост кэфа после 0:1
HEUR_WIN_FIRST = 0.6     # эвристика ТЗ: фаворит выиграл → забил первым
UNKNOWN_ORDER_W = 0.5    # оба забили в первом результативном периоде


def ro(db):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def poisson_p2plus(lam):
    return 1 - math.exp(-lam) * (1 + lam)


def main():
    db = ro(DB)
    results = db.execute("SELECT * FROM nhl_results").fetchall()
    goals_by_team, all_goals = defaultdict(list), []
    for r in results:
        snap = db.execute(
            "SELECT home, away FROM nhl_snapshots WHERE game_id=? LIMIT 1",
            (r["game_id"],)).fetchone()
        if not snap:
            continue
        goals_by_team[snap["home"]].append(r["hg"])
        goals_by_team[snap["away"]].append(r["ag"])
        all_goals += [r["hg"], r["ag"]]
    league_lam = sum(all_goals) / len(all_goals) if all_goals else 3.0

    rows, skip_line, skip_first = [], 0, 0
    confirmed = heuristic = unknown = 0
    for r in results:
        snap = db.execute(
            "SELECT id, home, away, start, taken_at FROM nhl_snapshots "
            "WHERE game_id=? AND taken_at < start ORDER BY id DESC LIMIT 1",
            (r["game_id"],)).fetchone()
        if not snap:
            continue
        ml = db.execute(
            "SELECT side, fair FROM nhl_lines WHERE snapshot_id=? AND market='ml'",
            (snap["id"],)).fetchall()
        fair = {m["side"]: m["fair"] for m in ml}
        if "home" not in fair or "away" not in fair:
            continue
        fav = "home" if fair["home"] >= fair["away"] else "away"
        und = "away" if fav == "home" else "home"
        fav_g, und_g = (r["hg"], r["ag"]) if fav == "home" else (r["ag"], r["hg"])
        # первый гол: подтверждение периодными голами или эвристика ТЗ
        w, kind = 0.0, None
        periods = [(r[f"hp{k}"], r[f"ap{k}"]) for k in (1, 2, 3)]
        if all(h is not None and a is not None for h, a in periods):
            for h, a in periods:
                if h + a == 0:
                    continue
                fh, ua = (h, a) if fav == "home" else (a, h)
                if fh > 0 and ua == 0:
                    w, kind = 1.0, "confirmed"
                elif ua > 0 and fh == 0:
                    w, kind = 0.0, "dog_first"
                else:
                    w, kind = UNKNOWN_ORDER_W, "unknown"
                break
        if kind is None:
            if fav_g > und_g:
                w, kind = HEUR_WIN_FIRST, "heuristic"
            else:
                skip_first += 1
                continue
        if w == 0.0:
            skip_first += 1
            continue
        line = db.execute(
            "SELECT ru, best FROM nhl_lines WHERE snapshot_id=? AND market='spreads' "
            "AND side=? AND point='1.5'", (snap["id"], und)).fetchone()
        pre = (line["ru"] or line["best"]) if line else None
        if not pre:
            skip_line += 1
            continue
        live = pre * LIVE_MULT
        team = snap["home"] if und == "home" else snap["away"]
        tg = goals_by_team.get(team) or []
        lam = sum(tg) / len(tg) if tg else league_lam
        p2 = poisson_p2plus(lam)
        win = 1 if (fav_g - und_g) <= 1 else 0
        form = db.execute(
            "SELECT last10_pdo, gsax60, shots_for FROM nhl_team_form "
            "WHERE team=? AND taken_at <= ? ORDER BY taken_at DESC LIMIT 1",
            (team, snap["start"])).fetchone()
        rows.append({"game": r["game_id"], "match": f"{snap['home']} — {snap['away']}",
                     "dog": team, "w": w, "kind": kind, "pre": pre, "live": live,
                     "lam": lam, "p2": p2, "win": win,
                     "ev_spec": p2 * live - 1, "ev_fact": win * live - 1,
                     "form": form})
        confirmed += kind == "confirmed"
        heuristic += kind == "heuristic"
        unknown += kind == "unknown"

    def agg(rs):
        n = sum(x["w"] for x in rs)
        if not n:
            return None
        return {"n": n, "n_raw": len(rs),
                "winrate": sum(x["w"] * x["win"] for x in rs) / n,
                "ev_spec": sum(x["w"] * x["ev_spec"] for x in rs) / n,
                "ev_fact": sum(x["w"] * x["ev_fact"] for x in rs) / n}

    base = agg(rows)
    with_form = [x for x in rows if x["form"] is not None]
    filtered = [x for x in with_form
                if (x["form"]["last10_pdo"] or 0) > 1.0
                and (x["form"]["gsax60"] or 0) > 0]
    filt = agg(filtered)

    print("=== Симуляция «догон после первого гола»: фора андердога +1.5 ===")
    print(f"матчей в nhl_results: {len(results)}; вошло в расчёт: {len(rows)} "
          f"(подтверждённый первый гол: {confirmed}, эвристика 0.6: {heuristic}, "
          f"порядок неизвестен 0.5: {unknown})")
    print(f"исключено: андердог забил первым/фаворит не выиграл без периодных "
          f"голов: {skip_first}; нет прематч-форы +1.5: {skip_line}")
    print(f"лайв-кэф = прематч × {LIVE_MULT}; λ Пуассона = средние голы команды "
          f"из nhl_results (лига {league_lam:.2f})")
    hdr = f"{'когорта':<28}{'n_eff':>7}{'winrate':>9}{'EV_spec':>9}{'EV_fact':>9}"
    print(hdr)
    for name, a in (("без фильтра", base), ("с фильтром PDO10>1 & GSAx>0", filt)):
        if a is None:
            print(f"{name:<28}{'0':>7}{'—':>9}{'—':>9}{'—':>9}")
        else:
            print(f"{name:<28}{a['n']:>7.1f}{a['winrate'] * 100:>8.1f}%"
                  f"{a['ev_spec'] * 100:>8.1f}%{a['ev_fact'] * 100:>8.1f}%")
    print(f"матчей с формой андердога ДО старта: {len(with_form)} "
          f"(nhl_team_form заполняется с 17.12 13:59 UTC)")
    if rows:
        shots = [x["form"]["shots_for"] for x in with_form
                 if x["form"]["shots_for"]]
        lam_shots = sum(shots) / len(shots) if shots else 30.0
        ev_shots = poisson_p2plus(lam_shots) * (
            sum(x["live"] for x in rows) / len(rows)) - 1
        print(f"\n[отвергнуто] формула ТЗ λ=shots_for/60×60={lam_shots:.1f} "
              f"(броски, не голы): P(2+)={poisson_p2plus(lam_shots):.4f} → "
              f"EV≈{ev_shots * 100:+.1f}% — фиктивный перевес, не используем")
        print("\nпримеры (первые 8):")
        for x in rows[:8]:
            print(f"  {x['match']}: андердог {x['dog']}, первый гол {x['kind']} "
                  f"(w={x['w']}), прематч {x['pre']:.2f} → лайв {x['live']:.2f}, "
                  f"λ={x['lam']:.2f}, P(2+)={x['p2']:.2f}, "
                  f"выигрыш={'да' if x['win'] else 'нет'}, "
                  f"EV_fact={x['ev_fact'] * 100:+.1f}%")
    print("\n=== рекомендация ===")
    a = filt if filt and filt["n"] >= 50 else base
    label = "с фильтром" if a is filt else "без фильтра (фильтр пуст/мал)"
    if a is None or a["n"] < 50:
        print(f"НЕДОСТАТОЧНО ДАННЫХ: n_eff={a['n'] if a else 0:.1f} < 50 "
              f"({label}). Вывод о рабочести стратегии делать нельзя; "
              f"накопление истории продолжится evening-settle.")
    elif a["ev_fact"] > 0.03:
        print(f"СТРАТЕГИЯ РАБОЧАЯ ({label}): EV_fact {a['ev_fact'] * 100:+.1f}% "
              f"при n={a['n']:.0f} — можно строить лайв-систему (полуавтомат).")
    elif a["ev_fact"] < 0:
        print(f"ИДЕЯ НЕ РАБОТАЕТ ({label}): EV_fact {a['ev_fact'] * 100:+.1f}% "
              f"— маржа лайва съедает edge.")
    else:
        print(f"НЕОДНОЗНАЧНО ({label}): EV_fact {a['ev_fact'] * 100:+.1f}% "
              f"при n={a['n']:.0f} — между 0 и +3%, edge не доказан.")


if __name__ == "__main__":
    main()
