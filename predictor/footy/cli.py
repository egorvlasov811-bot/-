"""Командная строка footy.

Примеры:
  python -m footy demo
  python -m footy predict examples/match_rma_mci.json --bankroll 1000
  python -m footy fetch --home "Real Madrid" --away "Man City" \
        --provider football-data --last 8
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional

from . import accumulator as acc
from . import backtest as bt
from . import calibrate as cal
from . import profile as prof
from . import ratings as rt
from . import report
from . import round_analyzer as ra
from . import sgp as sgpmod
from . import teams
from .analysis import LeagueContext, MatchContext, analyze, injury_multiplier
from .data import get_provider, load_match_file, load_slate_file
from .examples_data import demo_match


def _load_dotenv(path: str = ".env") -> None:
    """Минимальный загрузчик .env (KEY=VALUE), без внешних зависимостей."""
    for candidate in (path, os.path.join(os.path.dirname(__file__), "..", path)):
        if os.path.isfile(candidate):
            with open(candidate, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            return


def _emit(rep, args: argparse.Namespace, odds: Optional[dict] = None) -> None:
    blend = getattr(args, "blend", 0.0) or 0.0
    if args.json:
        d = _report_to_dict(rep)
        if blend > 0 and odds and "1x2" in odds:
            d["blend_weight"] = blend
            d["1x2_blended"] = {
                k: round(v, 4)
                for k, v in cal.blend_1x2_with_odds(
                    rep.one_x_two, odds["1x2"], blend).items()
            }
        print(json.dumps(d, ensure_ascii=False, indent=2))
    else:
        print(report.render(rep, bankroll=args.bankroll))
        if blend > 0 and odds and "1x2" in odds:
            print()
            print(_blend_note(rep, odds["1x2"], blend))


def _blend_note(rep, odds_1x2: dict, weight: float) -> str:
    """Строка сравнения: модель vs рынок (без маржи) vs бленд — по 1X2."""
    from .value import remove_margin
    raw = {k: odds_1x2[k] for k in ("home", "draw", "away") if k in odds_1x2}
    market = remove_margin(raw)
    blended = cal.blend_1x2_with_odds(rep.one_x_two, odds_1x2, weight)
    tags = {"home": "П1", "draw": "X ", "away": "П2"}
    lines = [f"ТОЧНОСТЬ — бленд с рынком (вес рынка {weight:.0%}):",
             f"  {'':6}{'модель':>9}{'рынок':>9}{'бленд':>9}"]
    for k in ("home", "draw", "away"):
        lines.append(f"  {tags[k]:<6}{rep.one_x_two[k]*100:>8.1f}%"
                     f"{market.get(k, 0)*100:>8.1f}%{blended[k]*100:>8.1f}%")
    lines.append("  (бленд — самая точная точечная оценка; value считается по "
                 "чистой модели)")
    return "\n".join(lines)


_report_to_dict = report.report_to_dict


def cmd_demo(args: argparse.Namespace) -> int:
    home, away, league, ctx, odds = demo_match()
    rep = analyze(home, away, league, ctx, odds)
    _emit(rep, args, odds)
    return 0


def _apply_profile(args: argparse.Namespace, ctx: MatchContext) -> None:
    """Подхватывает профиль калибровки и применяет его к ctx (если не --no-profile)."""
    if getattr(args, "no_profile", False):
        return
    path = getattr(args, "profile", None) or prof.DEFAULT_PATH
    loaded = prof.load_profile(path)
    if not loaded:
        return
    applied = prof.apply_to_ctx(ctx, loaded)
    if applied and not args.json:
        vals = ", ".join(f"{k}={getattr(ctx, k):g}" for k in applied)
        print(f"Профиль калибровки применён ({path}): {vals}")


def _ratings_prior(args: argparse.Namespace, ctx: MatchContext,
                   home_name: str, away_name: str):
    """Фитит лиговый рейтинг из --ratings и возвращает приор λ для матча."""
    path = getattr(args, "ratings", None)
    if not path:
        return None
    matches = _load_history(path, args)
    hl, pg = _ratings_params(args)
    ref = matches[-1].date if matches else None
    book = rt.fit_ratings(matches, ref_date=ref, half_life_days=hl,
                          prior_games=pg,
                          prior_means=rt.newcomer_means(matches, ref) if ref else None,
                          normalize=True)
    pw = getattr(args, "prior_weight", None)
    if pw and pw > 0:
        ctx.prior_weight = pw
    elif ctx.prior_weight <= 0:
        # дефолт, если рейтинг задан, а вес — нет. На реальных лигах рейтинг
        # по всей истории заметно точнее формы (бэктест 5 лиг × 4 сезона).
        ctx.prior_weight = 0.8
    # названия в CSV и в API различаются («Man City» / «Manchester City FC»)
    h_key = teams.best_match(home_name, book.teams) or home_name
    a_key = teams.best_match(away_name, book.teams) or away_name
    lh, la = book.expected_goals(h_key, a_key)
    if not args.json:
        known = h_key in book.teams and a_key in book.teams
        tag = "" if known else " [команды нет в истории → средняя сила лиги]"
        print(f"Приор силы: {home_name} {lh:.2f} — {la:.2f} {away_name} "
              f"(вес {ctx.prior_weight:.0%}, лига {len(book.teams)} команд){tag}")
    return (lh, la)


def cmd_predict(args: argparse.Namespace) -> int:
    home, away, league, ctx, odds = load_match_file(args.input)
    _apply_profile(args, ctx)
    prior = _ratings_prior(args, ctx, home.name, away.name)
    rep = analyze(home, away, league, ctx, odds, prior=prior)
    _emit(rep, args, odds)
    return 0


def cmd_rate(args: argparse.Namespace) -> int:
    matches = _load_history(args.input, args)
    hl, pg = _ratings_params(args)
    book = rt.fit_ratings(matches, ref_date=matches[-1].date if matches else None,
                          half_life_days=hl, prior_games=pg)
    if args.json:
        print(json.dumps({
            "mu": round(book.mu, 4), "home_adv": round(book.home_adv, 4),
            "teams": {t: {"attack": round(r.attack, 4),
                          "defense": round(r.defense, 4), "games": r.games}
                      for t, r in book.teams.items()},
        }, ensure_ascii=False, indent=2))
    else:
        print(rt.render_ratings(book, top=args.top,
                                only=rt.active_teams(matches)))
    return 0


def _load_history(spec, args: argparse.Namespace):
    """История из одного/нескольких файлов (маски, запятые), с источником кэфов."""
    return bt.load_history(spec, odds_source=getattr(args, "odds_source", "b365"))


def _ratings_params(args: argparse.Namespace):
    """(half_life_days, prior_games): флаги > профиль калибровки > дефолты."""
    loaded = None if getattr(args, "no_profile", False) else \
        prof.load_profile(getattr(args, "profile", None) or prof.DEFAULT_PATH)
    loaded = loaded or {}
    hl = getattr(args, "half_life", None) or loaded.get("half_life_days") or 365.0
    pg = getattr(args, "prior_games", None)
    if pg is None:
        pg = loaded.get("prior_games", 5.0)
    return float(hl), float(pg)


def _team_form(provider, team, last, with_xg, competition=None):
    """Форма команды с опциональным xG (если провайдер умеет)."""
    try:
        return provider.team_form(team, last=last, with_xg=with_xg)
    except TypeError:
        pass
    if competition:
        try:
            return provider.team_form(team, last=last, competition=competition)
        except TypeError:
            pass
    return provider.team_form(team, last=last)


def cmd_fetch(args: argparse.Namespace) -> int:
    _load_dotenv()
    kwargs = {}
    if args.season:
        kwargs["season"] = args.season
    provider = get_provider(args.provider, **kwargs)
    home_form = _team_form(provider, args.home, args.last, args.with_xg,
                           args.competition)
    away_form = _team_form(provider, args.away, args.last, args.with_xg,
                           args.competition)
    home_form.name, away_form.name = args.home, args.away

    home_mult, away_mult = args.home_mult, args.away_mult
    notes = []
    if args.injuries and hasattr(provider, "injuries"):
        h_inj = provider.injuries(args.home)
        a_inj = provider.injuries(args.away)
        home_mult *= injury_multiplier(len(h_inj))
        away_mult *= injury_multiplier(len(a_inj))
        notes.append(f"Травмы: {args.home} — {len(h_inj)}, {args.away} — {len(a_inj)}")

    league = LeagueContext(home_goals=args.league_home, away_goals=args.league_away)
    ctx = MatchContext(home_mult=home_mult, away_mult=away_mult, notes=notes)
    _apply_profile(args, ctx)

    odds = None
    if args.odds:
        with open(args.odds, "r", encoding="utf-8") as f:
            odds = json.load(f)
    elif args.live_odds:
        events = _live_events(args.competition, args.odds_mode)
        odds = ra.lookup_odds(
            {ra._odds_key(e.home, e.away): e.odds for e in events if e.odds},
            args.home, args.away)
        if odds is None and not args.json:
            print(f"Кэфы не найдены: матча {args.home} — {args.away} нет среди "
                  f"ближайших в линии ({args.competition}).")

    prior = _ratings_prior(args, ctx, args.home, args.away)
    rep = analyze(home_form, away_form, league, ctx, odds, prior=prior)
    if notes and not args.json:
        print("; ".join(notes))
    _emit(rep, args, odds)
    return 0


def _live_events(competition: str, mode: str):
    _load_dotenv()
    from .data.oddsapi import OddsApiProvider
    return OddsApiProvider().events(competition, mode=mode)


def cmd_odds(args: argparse.Namespace) -> int:
    events = _live_events(args.competition, args.mode)
    if args.save:
        with open(args.save, "w", encoding="utf-8") as f:
            json.dump({f"{e.home} vs {e.away}": e.odds for e in events if e.odds},
                      f, ensure_ascii=False, indent=2)
    if args.json:
        print(json.dumps([{"home": e.home, "away": e.away,
                           "commence": e.commence, "books": e.books,
                           "odds": e.odds} for e in events],
                         ensure_ascii=False, indent=2))
        return 0
    print(f"Линия {args.competition} ({args.mode}), матчей: {len(events)}")
    print(f"{'Дата (UTC)':<17}{'Матч':<40}{'П1':>6}{'X':>6}{'П2':>6}"
          f"{'ТБ2.5':>7}{'ТМ2.5':>7}{'конт':>6}")
    for e in events:
        x = e.odds.get("1x2", {})
        t = e.odds.get("totals", {}).get("2.5", {})
        f = lambda v: f"{v:.2f}" if v else "—"
        label = f"{e.home} — {e.away}"
        print(f"{e.commence[:16].replace('T', ' '):<17}{label[:39]:<40}"
              f"{f(x.get('home')):>6}{f(x.get('draw')):>6}{f(x.get('away')):>6}"
              f"{f(t.get('over')):>7}{f(t.get('under')):>7}{e.books:>6}")
    if args.save:
        print(f"\nСохранено: {args.save} (подавай в round --odds)")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    _load_dotenv()
    from .web import serve
    serve(args.host, args.port)
    return 0


def cmd_bot(args: argparse.Namespace) -> int:
    _load_dotenv()
    from .tgbot import run_bot
    run_bot()
    return 0


def cmd_miniapp(args: argparse.Namespace) -> int:
    _load_dotenv()
    from .miniapp import serve
    serve(args.host, args.port)
    return 0


def cmd_sandbox(args: argparse.Namespace) -> int:
    """Песочница: доступ по ID, ставки счёта Claude из чата, рейтинг, расчёт."""
    _load_dotenv()
    from . import sandbox as sb
    db = sb.connect(args.db)
    if args.action == "grant":
        sb.grant(db, int(args.uid), args.name or "")
        print(f"Доступ дан: {args.uid}")
    elif args.action == "revoke":
        sb.revoke(db, int(args.uid))
        print(f"Доступ убран: {args.uid}")
    elif args.action == "access":
        print("из .env:", sb.env_ids())
        for r in db.execute("SELECT * FROM sb_access"):
            print(r["uid"], r["name"], r["added_at"])
    elif args.action == "settle":
        print(f"Закрыто ставок: {len(sb.settle(db))}")
    elif args.action == "lab":
        print(sb.lab_report(db))
    elif args.action == "journal":
        from . import advice_journal
        rep = advice_journal.report(db, days=args.days, limit=args.limit)
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str)
              if args.json else advice_journal.render(rep))
    elif args.action == "events":
        cat = sb.Catalog()
        for e in sorted(cat.events().values(), key=lambda e: e["start_dt"]):
            if args.text and args.text.lower() not in f"{e['home']} {e['away']}".lower():
                continue
            print(e["id"], e["start"][:16], e["league"], f"{e['home']} — {e['away']}",
                  sb.main_odds(e))
            if args.text:
                for m in sb.markets(e):
                    print("   ", m["title"] + ":", ", ".join(f"{x['key']}={x['price']:g}"
                                                         for x in m["outcomes"]))
    elif args.action == "bet":
        # python -m footy sandbox bet --uid 0 --stake 300 --legs f1a2b3c4d5e6:1x2.home,...
        cat = sb.Catalog()
        legs = [dict(zip(("id", "key"), x.split(":", 1))) for x in (args.legs or "").split(",") if x]
        r = sb.place(db, cat, int(args.uid or sb.CLAUDE), legs, args.stake, accept_changes=True)
        print(f"Ставка №{r['bet_id']}: {r['stake']:g} × {r['price']:g}, счёт {r['balance']:.0f}")
    else:
        for i, p in enumerate(sb.leaders(db), 1):
            roi = f"{p['roi'] * 100:+.1f}%" if p["roi"] is not None else "—"
            print(f"{i}. {p['name']}: {p['total']:.0f} (счёт {p['balance']:.0f}, "
                  f"в игре {p['in_play']:.0f}), ставок {p['settled']}, ROI {roi}")
    return 0


def cmd_tips_journal(args: argparse.Namespace) -> int:
    """Журнал всех советов модели и зашедших событий песочницы."""
    _load_dotenv()
    from . import advice_journal
    db = advice_journal.connect(args.db)
    if args.daily:
        rows = advice_journal.daily_pnl(db, days=args.days, bankroll=args.bankroll)
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str)
              if args.json else advice_journal.render_daily(rows))
        return 0
    rep = advice_journal.report(db, days=args.days, limit=args.limit)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
    else:
        print(advice_journal.render(rep))
    return 0


def cmd_real_bet(args: argparse.Namespace) -> int:
    """Журнал реальных ставок: add — ввод, settle — расчёт, stats — когорты."""
    _load_dotenv()
    from datetime import date as date_cls
    from . import real_bets as rb
    db = rb.connect(args.db)
    if args.action == "add":
        if args.no_input or args.match:
            if not args.match or args.market is None or args.stake_pct is None or args.odds is None:
                print("Ошибка: в неинтерактивном режиме нужны --match, --market, "
                      "--stake-pct и --odds", file=sys.stderr)
                return 1
            bet_id = rb.add_bet(
                db, date=args.date or date_cls.today().isoformat(),
                sport=args.sport or "nhl", match=args.match, market=args.market,
                side=args.side or "", point=args.point or "",
                stake_pct=rb.parse_stake_pct(args.stake_pct),
                odds=args.odds, fair_prob=rb.parse_prob(args.fair_prob or ""),
                ev=args.ev, actual_result=rb.parse_result(args.result or "open"),
                note=args.note or "")
            row = db.execute("SELECT * FROM real_bets WHERE id=?", (bet_id,)).fetchone()
            print(rb.render_bet(row))
            if row["stake_pct"] > rb.WARN_STAKE_PCT:
                print("⚠️ Ставка выше рабочего лимита 0.7% банка для одинаров.")
        else:
            return rb.interactive_add(db, args)
    elif args.action == "list":
        print(rb.render_list(db, status=args.status))
    elif args.action == "settle":
        res = args.result or input("Реальный исход (won / lost / void / open): ")
        row = rb.settle_bet(db, int(args.id), res, closing=args.closing)
        if row is None:
            print(f"Ставка №{args.id} не найдена в real_bets", file=sys.stderr)
            return 1
        print(rb.render_bet(row))
    else:
        rep = rb.stats(db, days=args.days, sport=args.sport,
                       merge_points=args.merge_points)
        print(json.dumps(rep, ensure_ascii=False, indent=2)
              if args.json else rb.render_stats(rep))
    return 0


def cmd_clv_report(args: argparse.Namespace) -> int:
    """CLV реальных ставок: средний, % положительных, когорты спорт×рынок×кэф."""
    _load_dotenv()
    from . import real_bets as rb
    db = rb.connect(args.db)
    rep = rb.clv_report(db, days=args.days, sport=args.sport)
    print(json.dumps(rep, ensure_ascii=False, indent=2)
          if args.json else rb.render_clv(rep))
    return 0


def cmd_shadow_report(args: argparse.Namespace) -> int:
    """Shadow-ставки (stake=0): winrate/CLV советов «можно»/низкий EV, без P&L."""
    _load_dotenv()
    from . import real_bets as rb
    db = rb.connect(args.db)
    rep = rb.shadow_report(db, days=args.days)
    print(json.dumps(rep, ensure_ascii=False, indent=2)
          if args.json else rb.render_shadow(rep))
    return 0


def cmd_pattern_report(args: argparse.Namespace) -> int:
    """Рабочие паттерны (market, side) советов «можно» за период: аналитика
    для отбора, не гейт ставок."""
    _load_dotenv()
    from . import hockey_journal as hj, settle_loop
    db = hj.connect(args.db)
    pats = settle_loop.working_patterns(db, days=args.days)
    print(json.dumps(pats, ensure_ascii=False, indent=2)
          if args.json else settle_loop.render_patterns(pats, days=args.days))
    return 0


def cmd_funnel_report(args: argparse.Namespace) -> int:
    """Воронка отбора (24.12): статистика тени по (sport, market, side) и
    статус гейта (approved/toxic/insufficient/watch). Пересчитывает funnel_stats."""
    _load_dotenv()
    from . import hockey_journal as hj, funnel
    db = hj.connect(args.db)
    funnel.compute_funnel_stats(db, days=args.days)
    rows = funnel.all_rows(db)
    print(json.dumps(rows, ensure_ascii=False, indent=2)
          if args.json else funnel.render_funnel(rows))
    return 0


def cmd_snapshot_all(args: argparse.Namespace) -> int:
    """Плановые снимки линий (фикс-агент 21:00 МСК + динамик за 1–3 ч до матча).
    NHL/NBA — The Odds API (~3 кредита на вид спорта), футбол — бесплатный
    football-data. Кэш обходится только если задан FOOTY_ODDS_CACHE_TTL=0
    (так настроены агенты); ручной клик «обновить линию» работает отдельно
    через /api/refresh-line."""
    _load_dotenv()
    from datetime import datetime, timedelta, timezone
    from .service import FootyService
    from . import journal
    sports = {s.strip() for s in args.sport.split(",")}
    unknown = sports - {"all", "nhl", "nba", "khl", "football"}
    if unknown:
        print(f"неизвестный вид спорта: {', '.join(sorted(unknown))} "
              "(all | nhl | nba | khl | football, можно список через запятую)")
        return 2
    if "all" in sports:
        sports = {"nhl", "nba", "khl", "football"}
    msk = timezone(timedelta(hours=3))
    stamp = datetime.now(msk).strftime("%F %T МСК")
    fs = FootyService()
    counts = {}
    if "nhl" in sports:
        from . import hockey_journal as hj
        from .hockey_service import HockeyService
        svc = HockeyService()
        svc.odds_provider = fs.odds_provider
        svc.extra_full = args.extra_full
        counts["nhl"] = hj.snapshot_all(svc, hj.connect(args.db), hours=args.window)
    if "nba" in sports:
        from . import basketball_journal as bj
        from .basketball_service import BasketballService
        svc = BasketballService()
        svc.odds_provider = fs.odds_provider
        svc.extra_full = args.extra_full
        counts["nba"] = bj.snapshot_all(svc, bj.connect(args.db), hours=args.window)
    if "khl" in sports:
        from . import hockey_journal as hj
        counts["khl"] = hj.snapshot_khl(fs.odds_provider, hj.connect(args.db),
                                        hours=args.window)
    if "football" in sports:
        db = journal.connect(args.db or journal.DEFAULT_DB)
        counts["football"] = journal.record(fs, db, journal.DEFAULT_COMPS,
                                            window_hours=args.window)
        journal.update_results(fs, db)
    print(f"[{stamp}] снимки: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    from . import preliminary_picks
    preliminary_picks.maybe_notify(args.db)   # авто-рассылка после фикс/динамик
    return 0


def cmd_snapshot_scheduler(args: argparse.Namespace) -> int:
    """Динамический снимок: snapshot-all только при матчах NHL/NBA через 1–3 ч."""
    _load_dotenv()
    from . import snapshot_scheduler as ss
    rep = ss.run(db_path=args.db)
    if not rep["ran"]:
        print("матчей NHL/NBA в окне 1–3 ч нет — снимок не нужен (0 кредитов)")
    else:
        print(f"snapshot-all: код {rep['code']}, матчей в окне: {len(rep['matches'])}")
    return 0


def cmd_auto_audit(args: argparse.Namespace) -> int:
    """Аудит модели по CLV real_bets + рекомендации (без авто-ставок)."""
    _load_dotenv()
    from . import auto_audit, real_bets as rb
    db = rb.connect(args.db)
    rep = auto_audit.audit(db, days=args.days)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
    else:
        print(auto_audit.render(rep))
    if args.send:
        ids = [int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
               .replace(" ", "").split(",") if x]
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if not ids or not token:
            print("(TELEGRAM_ALLOWED_IDS/TELEGRAM_BOT_TOKEN не заданы — отправка пропущена)")
            return 0
        from .tgbot import _http_api
        api = _http_api(token)
        text = auto_audit.render(rep)
        for chat in ids:
            api("sendMessage", {"chat_id": chat, "text": text,
                                "disable_web_page_preview": True})
        print(f"аудит отправлен: {len(ids)} получателей")
    return 0


def cmd_recalibrate(args: argparse.Namespace) -> int:
    """Ручная калибровка модельных вероятностей по real_bets (Platt)."""
    _load_dotenv()
    from . import calibration
    db = calibration.connect(args.db)
    reps = calibration.recalibrate(db, sport=args.sport)
    print(json.dumps(reps, ensure_ascii=False, indent=2, default=str) if args.json
          else calibration.render_recalibration(reps))
    return 0


def cmd_find_patterns(args: argparse.Namespace) -> int:
    """Residuals факт−модель по когортам real_bets (значимо при n≥30)."""
    _load_dotenv()
    from . import pattern_finder, real_bets as rb
    db = rb.connect(args.db)
    patterns = pattern_finder.find(db, days=args.days)
    print(json.dumps(patterns, ensure_ascii=False, indent=2, default=str) if args.json
          else pattern_finder.render(patterns))
    return 0


def cmd_exposure(args: argparse.Namespace) -> int:
    """Дневная экспозиция с учётом корреляции ставок (риск-слой, не ставки)."""
    _load_dotenv()
    from . import exposure, real_bets as rb
    db = rb.connect(args.db)
    rep = exposure.report(db, date=args.date, source=args.source)
    print(json.dumps(rep, ensure_ascii=False, indent=2, default=str) if args.json
          else exposure.render(rep))
    return 0


def cmd_mc(args: argparse.Namespace) -> int:
    """Монте-Карло банка по когортам из БД (0 запросов к API, не автоставка)."""
    _load_dotenv()
    from . import mc_sim, real_bets as rb
    db = rb.connect(args.db)
    rows = mc_sim.run(db, bank=args.bank, days=args.days, source=args.source,
                      cohort=args.cohort, runs=args.runs, daily_stop=args.daily_stop)
    try:
        real_n = db.execute("SELECT COUNT(*) FROM real_bets").fetchone()[0]
    except Exception:
        real_n = 0
    print(json.dumps(rows, ensure_ascii=False, indent=2, default=str) if args.json
          else mc_sim.render(rows, args.bank, real_n=real_n, source=args.source))
    return 0


def cmd_model_audit(args: argparse.Namespace) -> int:
    """Прозрачность: входные данные модели + аудит (reliability/CLV/паттерны)."""
    _load_dotenv()
    from . import journal, model_audit
    db = journal.connect(args.db or journal.DEFAULT_DB)
    inp = model_audit.inputs(db)
    rep = model_audit.audit(db, days=args.days)
    if args.json:
        print(json.dumps({"inputs": inp, "audit": rep}, ensure_ascii=False,
                         indent=2, default=str))
    else:
        print(model_audit.render(rep, inp))
    return 0


def cmd_preliminary(args: argparse.Namespace) -> int:
    """Предварительные ставки: ноги модели ≥68% после фикс-снимка 21:00 МСК."""
    _load_dotenv()
    from . import preliminary_picks as pp
    db = pp.connect(args.db)
    picks = pp.collect_picks(db, sport=args.sport, min_prob=args.min_prob,
                             hours_before=args.hours_before)
    if args.json:
        print(json.dumps(picks, ensure_ascii=False, indent=2, default=str))
    else:
        print(pp.render(picks))
    return 0


def cmd_itb_reference(args: argparse.Namespace) -> int:
    """Справка «Периодные рынки (тотал/ИТБ/фора)»: модель + цены Пари/Фонбет,
    EV, фичи; периодные тоталы/форы — рынок Shin из extra_lines."""
    _load_dotenv()
    from . import itb_reference as ir
    db = ir.pp.connect(args.db)
    matches = ir.collect(db, sport=args.sport, value_only=args.value_only)
    if args.json:
        print(json.dumps(matches, ensure_ascii=False, indent=2, default=str))
    else:
        print(ir.render(matches))
    return 0


def cmd_feature_validate(args: argparse.Namespace) -> int:
    """Валидация shadow-фич на всех исходах снятых матчей: Brier без/с фичей."""
    _load_dotenv()
    from . import feature_validate as fv, journal
    db = journal.connect(args.db or journal.DEFAULT_DB)
    res = fv.validate(db, sport=args.sport)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    else:
        print(fv.render(res))
    return 0


def cmd_combo(args: argparse.Namespace) -> int:
    """Экспрессы из периодных ног NHL: joint с корреляцией, правила, стейк."""
    _load_dotenv()
    if args.sport != "nhl":
        print("combo пока только --sport nhl (периодные ноги NHL)")
        return 2
    from . import combo, hockey_journal as hj
    db = hj.connect(args.db)
    rep = combo.build(db, window=args.window, max_legs=args.max_legs)
    print(json.dumps(rep, ensure_ascii=False, indent=2, default=str) if args.json
          else combo.render(rep))
    return 0


def cmd_evening_settle(args: argparse.Namespace) -> int:
    """Вечерний settle-прогон: grade советов + расчёт real_bets + needs_manual."""
    _load_dotenv()
    from . import settle_loop
    from . import journal
    db = journal.connect(args.db or journal.DEFAULT_DB)
    rep = settle_loop.evening_settle(db, date=args.date)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"settle за {rep['date']}: рассчитано советов {rep['graded']}, "
              f"реальных ставок {len(rep['real_settled'])}, "
              f"needs_manual {len(rep['needs_manual'])}, "
              f"без результата {rep['still_open']}")
        for m in rep["needs_manual"]:
            print(f"  ⚠️ вручную: {m['match']} · {m['bet']}")
        for r in rep["real_settled"]:
            clv = f" · CLV {r['clv'] * 100:+.2f}%" if r["clv"] is not None else ""
            print(f"  💰 ставка №{r['id']}: {r['result']}{clv}")
        extra = settle_loop.render_extras(rep)
        if extra:
            print("\n".join(extra))
    return 0


def cmd_morning_report(args: argparse.Namespace) -> int:
    """Отчёт за день (авто-дата по МСК: до 12:00 — вчера, после — сегодня;
    --date приоритетнее): winrate, CLV, топ-3 промаха/захода с разбором."""
    _load_dotenv()
    from . import settle_loop
    from . import journal
    db = journal.connect(args.db or journal.DEFAULT_DB)
    rep = settle_loop.morning_report(db, date=args.date)
    print(json.dumps(rep, ensure_ascii=False, indent=2, default=str)
          if args.json else settle_loop.render_report(rep))
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    _load_dotenv()
    import re
    from . import picks, review
    db = picks.connect(args.db)
    print(re.sub(r"</?[a-z]+[^>]*>", "", review.run(db)).replace("&lt;", "<").replace("&gt;", ">"))
    return 0


def cmd_nhl_journal(args: argparse.Namespace) -> int:
    _load_dotenv()
    from . import hockey_journal as hj
    from .hockey_service import HockeyService
    db = hj.connect(args.db)
    if args.action == "run":
        svc = HockeyService()
        svc.light = args.light
        n = 0
        if args.snapshot:
            from .service import FootyService
            svc.odds_provider = FootyService().odds_provider
            n = hj.snapshot_all(svc, db, hours=args.window)
        r = hj.update_results(db, svc.data)
        print(f"Снимков NHL записано: {n}, результатов обновлено: {r}")
    else:
        print(hj.render_report(hj.report(db)))
    return 0


def cmd_nhl_injury(args: argparse.Namespace) -> int:
    """Ручные флаги травм НХЛ для фактора star_out (hockey_factors)."""
    _load_dotenv()
    from . import hockey_factors as hf
    db = hf.connect(args.db)
    if args.action == "add":
        if not args.team or not args.player:
            print("нужны --team и --player")
            return 2
        hf.add_injury(db, args.team, args.player, status=args.status, star=args.star)
        print(f"записано: {args.player} ({args.team}) — {args.status}"
              + (" ⭐ топ-бомбардир" if args.star else ""))
    elif args.action == "rm":
        db.execute("DELETE FROM nhl_injuries WHERE team=? AND player=?",
                   (args.team, args.player))
        db.commit()
        print("удалено")
    else:
        rows = db.execute("SELECT * FROM nhl_injuries ORDER BY team").fetchall()
        if not rows:
            print("флагов травм нет")
        for r in rows:
            print(f"{r['team']}: {r['player']} — {r['status']}"
                  + (" ⭐" if r["is_star"] else "") + f" ({r['updated_at']})")
    return 0


def cmd_sgp_us(args: argparse.Namespace) -> int:
    """SGP НБА/НХЛ: совместная вероятность 2–4 ног одного матча."""
    _load_dotenv()
    from . import us_sgp
    legs = [tuple(p.split(":")) for p in args.pick]
    if args.sport == "nhl":
        from .hockey_service import HockeyService
        svc = HockeyService()
        mdl = svc.model()                      # заодно оценит ot_home
        g = svc.find(args.home, args.away)
        if g is None:
            print("матч NHL не найден в ближайших — проверь названия")
            return 1
        v = svc.analyze(g)
        lh, la = v.reg_lams or (v.model["lam_home"], v.model["lam_away"])
        res = us_sgp.nhl_sgp(mdl.matrix(lh, la), svc.params.ot_home,
                             legs, args.odds)
        print(us_sgp.render_us(g.home, g.away, res, args.bankroll))
    else:
        from .basketball_service import BasketballService
        svc = BasketballService()
        model, _ = svc.model()
        g = svc.find(args.home, args.away)
        if g is None:
            print("матч NBA не найден в ближайших — проверь названия")
            return 1
        v = svc.analyze(g)
        res = us_sgp.nba_sgp(v.model, legs, model, args.odds)
        print(us_sgp.render_us(g.home, g.away, res, args.bankroll))
    return 0


def cmd_import_archive(args: argparse.Namespace) -> int:
    """Импорт текстовой выгрузки ТГ-бота в архив picks."""
    _load_dotenv()
    from . import import_archive
    with open(args.file, encoding="utf-8") as f:
        recs = import_archive.parse(f.read())
    settled = sum(1 for r in recs if r.result is not None)
    withprob = sum(1 for r in recs if r.prob is not None)
    if args.dry_run:
        print(f"распознано записей: {len(recs)} · с итогом: {settled} · со шансом: {withprob}")
        return 0
    from . import picks
    db = picks.connect(args.db)
    added, graded = import_archive.to_db(db, recs)
    print(f"добавлено: {added} (итоги проставлены: {graded}) · распознано всего: {len(recs)}, "
          f"с итогом {settled}, со шансом {withprob}")
    return 0


def cmd_nba_journal(args: argparse.Namespace) -> int:
    _load_dotenv()
    from . import basketball_journal as bj
    from .basketball_service import BasketballService
    db = bj.connect(args.db)
    if args.action == "run":
        svc = BasketballService()
        svc.light = args.light
        n = 0
        if args.snapshot:
            from .service import FootyService
            svc.odds_provider = FootyService().odds_provider
            n = bj.snapshot_all(svc, db, hours=args.window)
        r = bj.update_results(db, svc.data)
        print(f"Снимков NBA записано: {n}, результатов обновлено: {r}")
    else:
        print(bj.render_report(bj.report(db)))
    return 0


def cmd_journal(args: argparse.Namespace) -> int:
    _load_dotenv()
    from . import journal
    db = journal.connect(args.db or journal.DEFAULT_DB)
    if args.action == "calibrate":
        print(journal.render_calibration(journal.calibration(db)))
        return 0
    if args.action == "books":
        print(journal.render_books(journal.book_report(db)))
        return 0
    if args.action == "run":
        from .service import FootyService
        svc = FootyService()
        comps = args.comps.split(",") if args.comps else journal.DEFAULT_COMPS
        n = journal.record(svc, db, comps, window_hours=args.window)
        r = journal.update_results(svc, db)
        print(f"Снимков записано: {n}, результатов обновлено: {r}")
    else:
        rep = journal.report(db)
        print(json.dumps(rep, ensure_ascii=False, indent=2) if args.json
              else journal.render_report(rep))
    return 0


def cmd_picks(args: argparse.Namespace) -> int:
    _load_dotenv()
    from . import picks
    db = picks.connect(args.db)
    if args.action == "grade":
        print(f"Рассчитано: {picks.grade(db)}")
    elif args.action == "cards":
        print(picks.render_cards(picks.cards_calibration(db)))
    elif args.action == "paper":
        from . import paper
        print(paper.render(paper.connect(args.db)))
    elif args.action == "user":
        text = args.text if args.text else sys.stdin.read()
        cid, c = picks.record_user(db, text)
        print(f"Купон №{cid}: {len(c.legs)} ног" if cid else "Не понял ставку")
        for e in c.errors:
            print("  !", e)
    elif args.action == "add":
        # совет из чата: «Хоффенхайм - Лион: ж/к ТБ 3.5 1.64» + --prob/--kickoff
        from .coupon import split_match, split_price
        from .value import min_price
        h, a, bet = split_match(args.text)
        bet, price = split_price(bet)
        pid = picks.add_pick(db, source="footy", home=h, away=a, kickoff=args.kickoff,
                             bet=bet, prob=args.prob, price=price, book=args.book,
                             need=min_price(args.prob) if args.prob else None,
                             status=args.status, sport=args.sport)
        print(f"Записан №{pid}" if pid else "Уже есть")
    else:
        print(picks.render(picks.report(db, days=args.days)))
    return 0


def cmd_elo(args: argparse.Namespace) -> int:
    from . import own_elo
    print(own_elo.render(own_elo.tune_all()))
    return 0


def cmd_tune(args: argparse.Namespace) -> int:
    from . import tune
    print(tune.render(tune.tune_all()))
    return 0


def cmd_weights(args: argparse.Namespace) -> int:
    from . import journal, weights
    db = journal.connect(args.db or journal.DEFAULT_DB)
    print(weights.render(weights.save(db) if args.save else weights.fit(db)))
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    """Сигнал «Пари отстала» (таймер каждые 20 минут, без The Odds API)."""
    _load_dotenv()
    from . import vbank, watch
    from .data.rubk import RuBooks
    db = vbank.connect(args.db)
    ids = [int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
           .replace(" ", "").split(",") if x]
    if args.dry_run or not ids:
        out = []
        send, ids = (lambda chat, text: out.append(text)), [0]
    else:
        from .tgbot import _http_api
        api = _http_api(os.environ["TELEGRAM_BOT_TOKEN"])
        send = lambda chat, text: api("sendMessage", {
            "chat_id": chat, "text": text, "parse_mode": "HTML",
            "disable_web_page_preview": True})
        out = None
    n = watch.run(db, RuBooks(), send, ids)
    if out:
        print("\n\n".join(out))
    print(f"сигналов: {n}")
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    """Зашифрованная версионная копия базы + проверка восстановлением."""
    _load_dotenv()
    from . import backup
    from .journal import DEFAULT_DB
    if args.verify:
        res = backup.verify(args.verify, os.environ.get("FOOTY_BACKUP_KEY", ""), args.db)
        print(backup.render(res))
        return 0 if res.get("ok") else 1
    ids = [int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
           .replace(" ", "").split(",") if x]
    notify = None
    if ids and os.environ.get("TELEGRAM_BOT_TOKEN"):
        from .tgbot import _http_api
        api = _http_api(os.environ["TELEGRAM_BOT_TOKEN"])
        notify = lambda text: api("sendMessage", {"chat_id": ids[0], "text": text})
    return backup.run(args.db or DEFAULT_DB, args.dir or backup.DIR, notify)


def cmd_stats(args: argparse.Namespace) -> int:
    """Когортный аудит: ставки по спорту × рынку за 90 дней (win rate, ROI)."""
    from datetime import datetime, timedelta, timezone
    from . import journal
    db = journal.connect(args.db or journal.DEFAULT_DB)
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).date().isoformat()
    aliases = {"тоталы": "totals", "тотал": "totals", "форы": "spread", "фора": "spread",
               "исходы": "outcome", "исход": "outcome", "инд.тоталы": "team",
               "индтоталы": "team", "комбо": "combo", "угловые": "corners",
               "карточки": "cards", "победы": "ml", "п1п2": "ml"}
    market = aliases.get(args.market.lower(), args.market.lower())
    rows = db.execute("SELECT result, price FROM picks WHERE price IS NOT NULL "
                      "AND result IN (0, 1) AND sport=? AND grp=? "
                      "AND substr(kickoff, 1, 10) >= ?", (args.sport, market, since)).fetchall()
    print(f"Когорта: {args.sport} × {market} · последние {args.days} дней (с {since})")
    if not rows:
        print("ставок нет")
        return 0
    n = len(rows)
    won = sum(r["result"] for r in rows)
    avg_price = sum(r["price"] for r in rows) / n
    roi = sum((r["price"] - 1) if r["result"] else -1 for r in rows) / n
    print(f"ставок: {n} · win rate: {won / n * 100:.1f}% · средний кэф: {avg_price:.2f} "
          f"· ROI (флэт 1): {roi * 100:+.1f}%")
    return 0


def cmd_today(args: argparse.Namespace) -> int:
    """Валуи на сегодня: будущие матчи НХЛ/НБА из последних снимков линий."""
    from . import journal, value_bets as vb
    db = journal.connect(args.db or journal.DEFAULT_DB)
    rows = vb.find(db, min_ev=args.min_ev, limit=args.limit)
    if not rows:
        print("Сегодня валуев нет")
        return 0
    print(f"{'Лига':<5} | {'Матч':<44} | {'Рынок':<26} | {'Prob':>6} | {'Odds':>5} "
          f"| {'EV':>7} | Размер ставки")
    print("-" * 118)
    for r in rows:
        start = r["start"][5:16].replace("T", " ")          # ММ-ДД ЧЧ:ММ
        match = f"{r['home']} vs {r['away']}"
        print(f"{r['league']:<5} | {match:<44.44} | {vb.bet_label(r):<26.26} | "
              f"{r['prob'] * 100:5.1f}% | {r['odds']:5.2f} | {r['ev'] * 100:+6.2f}% | "
              f"{r['stake_pct'] * 100:.1f}% банка (~{vb.stake_size(r['ev']):.0f} ₽)")
    return 0


def cmd_daily_alerts(args: argparse.Namespace) -> int:
    from . import daily_alerts
    return daily_alerts.main([
        *(["--dry-run"] if args.dry_run else []),
        *(["--place"] if args.place else []),
        *(["--no-journal"] if args.no_journal else []),
        *(["--db", args.db] if args.db else [])])


def cmd_moves(args: argparse.Namespace) -> int:
    _load_dotenv()
    from .data.rubk import RuBooks
    from .data.rusnap import SnapStore, render_scan, scan
    print(render_scan(scan(RuBooks(), SnapStore(args.db), min_pp=args.min_pp)))
    return 0


def cmd_express(args: argparse.Namespace) -> int:
    _load_dotenv()
    from . import express as ex
    from . import journal, value_bets as vb
    if args.max_legs > ex.VALUE_MAX_LEGS:
        print("Ошибка: экспрессы из 4+ событий запрещены (максимум 3 ноги)",
              file=sys.stderr)
        return 1
    if args.sport in ("nhl", "nba") or args.min_combined_ev is not None:
        db = journal.connect(args.db or journal.DEFAULT_DB)
        exps = vb.find_value_expresses(
            db, max_legs=args.max_legs, min_leg_ev=args.min_leg_ev,
            min_combined_ev=args.min_combined_ev or ex.MIN_COMBINED_EV,
            sport=args.sport if args.sport in ("nhl", "nba") else None,
            limit=args.limit)
        if args.json:
            print(json.dumps([ex.value_express_to_dict(e) for e in exps],
                             ensure_ascii=False, indent=2))
        else:
            print(ex.render_value_table(exps, bankroll=args.bankroll, limit=args.limit))
        if args.place:
            n = vb.place_expresses(db, exps=exps, max_place=2)
            print(f"Записано экспрессов в контур value: {n}")
        return 0

    from .service import EXPRESS_COMPS, FootyService
    comps = EXPRESS_COMPS if args.competition == "ALL" else (args.competition,)
    kw = {"target": args.target} if args.target else {"min_prob": args.min_prob}
    v, considered, n = FootyService().express(comps, hours=args.hours, **kw)
    if args.json:
        print(json.dumps(ex.to_dict(v), ensure_ascii=False, indent=2))
    else:
        import re
        print(re.sub(r"</?[bi]>", "", ex.render_text(v, considered, n,
                                                     target=args.target))
              .replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))
    return 0


def cmd_digest(args: argparse.Namespace) -> int:
    _load_dotenv()
    from . import digest, journal
    from .service import FootyService
    db = journal.connect(args.db or journal.DEFAULT_DB)
    ids = [int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
           .replace(" ", "").split(",") if x]
    if args.dry_run or not ids:
        send, ids = (lambda chat, text: None), [0]
    else:
        from .tgbot import _http_api
        api = _http_api(os.environ["TELEGRAM_BOT_TOKEN"])
        send = lambda chat, text: api("sendMessage", {
            "chat_id": chat, "text": text, "parse_mode": "HTML",
            "disable_web_page_preview": True})
    text = digest.run(FootyService(), db, send, ids, with_odds=args.with_odds)
    if args.dry_run:
        import re
        print(re.sub(r"</?[bi]>", "", text).replace("&lt;", "<")
              .replace("&gt;", ">").replace("&amp;", "&"))
    else:
        print(f"Рассылка отправлена: {len(ids)} получателей")
    return 0


def cmd_tips(args: argparse.Namespace) -> int:
    _load_dotenv()
    from . import tips_service as ts
    from . import tipsters as tp
    from .service import FootyService
    cfg = tp.load_config(args.config) if args.config else tp.load_config()
    cands, stats = ts.collect(FootyService(), cfg)
    if args.json:
        print(json.dumps([{
            "sport": c.sport, "league": c.league, "start": c.start, "match": c.match,
            "bet": c.label, "tipsters": [v.pick.tipster for v in c.voices],
            "p_line": c.p_line, "p_est": round(c.p_est, 4), "best_price": c.best_price,
            "ev": round(c.ev, 4) if c.ev is not None else None,
            "confidence": c.confidence, "notes": c.notes} for c in cands],
            ensure_ascii=False, indent=2))
    else:
        print(ts.render(cands, stats, cfg, html=False))
    return 0


def cmd_alerts(args: argparse.Namespace) -> int:
    """Уведомления за час до матчей (запускается таймером каждые 10 минут)."""
    _load_dotenv()
    from . import alerts, journal
    from .service import FootyService
    db = journal.connect(args.db or journal.DEFAULT_DB)
    ids = [int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
           .replace(" ", "").split(",") if x]
    if args.dry_run or not ids:
        out = []
        send, ids = (lambda chat, text: out.append(text)), [0]
    else:
        from .tgbot import _http_api
        api = _http_api(os.environ["TELEGRAM_BOT_TOKEN"])
        send = lambda chat, text: api("sendMessage", {
            "chat_id": chat, "text": text, "parse_mode": "HTML",
            "disable_web_page_preview": True})
        out = None
    n = alerts.run(FootyService(), db, send, ids, alerts.comps_from_env(),
                   reserve=int(os.environ.get("FOOTY_ODDS_RESERVE", 50)),
                   tips_for=_tips_lookup(),
                   btts_reserve=int(os.environ.get("FOOTY_BTTS_RESERVE", 150)))
    if out is not None:
        import re
        for t in out:
            print(re.sub(r"</?[bi]>", "", t).replace("&lt;", "<").replace("&gt;", ">")
                  .replace("&amp;", "&"))
    print(f"Уведомлений по матчам: {n}")
    return 0


def _tips_lookup():
    """Проверенные каперы по матчу — без запросов линии (кредиты не тратит)."""
    try:
        from . import tipsters as tp
        from . import teams as tmod
        from .data.tipsources import BetBuddyRank
        bbr = BetBuddyRank()
        cfg = tp.load_config()
        ts = {("bbr", h): t for h, t in bbr.tipsters().items()}
        cands = tp.group(bbr.pending_picks(), ts, cfg)
    except Exception:
        return None

    def lookup(d):
        return [c for c in cands if c.sport == "football"
                and tmod.similarity(c.home, d["home"]) >= 0.8
                and tmod.similarity(c.away, d["away"]) >= 0.8]
    return lookup


def cmd_download(args: argparse.Namespace) -> int:
    from .data import history
    codes = [c for c in args.leagues.split(",") if c] if args.leagues else \
        [l.code for l in history.LEAGUES.values() if l.csv]
    seasons = history.recent_seasons(args.seasons)
    for code in codes:
        lg = history.league(code)
        paths = history.download(lg.code, seasons, args.dir)
        print(f"{lg.code:<4} {lg.csv:<4} {lg.name:<28} сезонов: {len(paths)}")
    print(f"Готово: {args.dir}/ (сезоны {seasons[0]}–{seasons[-1]})")
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    matches = _load_history(args.input, args)
    if args.model == "ratings":
        return _calibrate_ratings(args, matches)
    points = cal.grid_search(
        matches, metric=args.metric,
        min_matches=args.min_matches, form_window=args.form_window)
    valid = [p for p in points if p.n > 0]
    if args.save and valid:
        best = valid[0]
        path = prof.save_profile({
            "rho": best.rho, "decay": best.decay, "shrink_k": best.shrink_k,
            "metric": args.metric, "n": best.n,
            "log_loss": round(best.log_loss, 5), "brier": round(best.brier, 5),
        }, args.profile or prof.DEFAULT_PATH)
        if not args.json:
            print(f"Профиль сохранён: {path} "
                  f"(rho={best.rho:g}, decay={best.decay:g}, "
                  f"shrink_k={best.shrink_k:g})")
    if args.json:
        print(json.dumps([
            {"rho": p.rho, "decay": p.decay, "shrink_k": p.shrink_k,
             "n": p.n, "log_loss": round(p.log_loss, 5), "brier": round(p.brier, 5)}
            for p in points if p.n > 0][:args.top], ensure_ascii=False, indent=2))
    else:
        print(cal.render_calibration(points, top=args.top, metric=args.metric))
    return 0


def _calibrate_ratings(args: argparse.Namespace, matches) -> int:
    points = cal.grid_search_ratings(matches, min_matches=args.min_matches)
    valid = [p for p in points if p.n > 0]
    if args.save and valid:
        best = valid[0]
        path = prof.save_profile({
            "model": "ratings", "rho": best.rho,
            "half_life_days": best.half_life_days,
            "prior_games": best.prior_games, "metric": "logloss", "n": best.n,
            "log_loss": round(best.log_loss, 5),
            "market_log_loss": round(best.market_log_loss, 5),
        }, args.profile or prof.DEFAULT_PATH)
        if not args.json:
            print(f"Профиль сохранён: {path} (полураспад {best.half_life_days:g} д, "
                  f"псевдо-игр {best.prior_games:g}, rho={best.rho:g})")
    if args.json:
        print(json.dumps([
            {"half_life_days": p.half_life_days, "prior_games": p.prior_games,
             "rho": p.rho, "n": p.n, "log_loss": round(p.log_loss, 5),
             "market_log_loss": round(p.market_log_loss, 5)}
            for p in valid][:args.top], ensure_ascii=False, indent=2))
    else:
        print(cal.render_ratings_calibration(points, top=args.top))
    return 0


def cmd_sgp(args: argparse.Namespace) -> int:
    home, away, league, ctx, odds = load_match_file(args.input)
    _apply_profile(args, ctx)
    prior = _ratings_prior(args, ctx, home.name, away.name)
    rep = analyze(home, away, league, ctx, odds, prior=prior)
    res = sgpmod.same_game_parlay(rep, args.pick, book_odds=args.odds)
    if args.json:
        print(json.dumps({
            "home": home.name, "away": away.name,
            "legs": [{"selection": s, "prob": round(p, 4)} for s, p in res.legs],
            "joint_prob": round(res.joint_prob, 4),
            "naive_prob": round(res.naive_prob, 4),
            "correlation_ratio": round(res.correlation_ratio, 4),
            "fair_odds": round(res.fair_odds, 3),
            "book_odds": res.book_odds,
            "ev": round(res.ev, 4) if res.ev is not None else None,
            "kelly": round(res.kelly, 4) if res.kelly is not None else None,
        }, ensure_ascii=False, indent=2))
    else:
        print(sgpmod.render_sgp(home.name, away.name, res, bankroll=args.bankroll))
    return 0


def cmd_acca(args: argparse.Namespace) -> int:
    slate = load_slate_file(args.input)
    reports = []
    for label, home, away, league, ctx, odds in slate:
        reports.append((label, analyze(home, away, league, ctx, odds), odds))

    if args.by_prob:  # экспрессы по вероятности захода (коэффициенты не нужны)
        legs = [acc.best_prob_leg(lbl, rep, min_prob=args.min_prob)
                for lbl, rep, _ in reports]
        legs = [l for l in legs if l is not None]
        accas, considered = acc.build_prob_accumulators(
            legs, max_legs=args.max_legs, min_leg_prob=args.min_prob)
        print(acc.render_prob_accumulators(accas, considered,
                                           bankroll=args.bankroll))
        return 0

    legs = []
    for label, rep, odds in reports:
        legs.extend(acc.collect_legs(label, rep, odds))
    sug = acc.build_accumulators(
        legs, max_legs=args.max_legs, min_leg_ev=args.min_ev,
        blend=args.blend, safe_min_odds=args.safe_odds,
        kelly_frac=args.kelly_frac)
    if args.json:
        print(json.dumps(_acca_to_dict(sug, args.blend), ensure_ascii=False,
                         indent=2))
    else:
        print(acc.render_accumulators(sug, blend=args.blend,
                                      bankroll=args.bankroll))
    return 0


def _acca_to_dict(sug, blend: float) -> dict:
    def one(a):
        return {
            "folds": a.folds, "book_odds": round(a.book_odds, 3),
            "model_prob": round(a.model_prob, 4),
            "fair_odds": round(a.fair_odds, 3), "ev": round(a.ev, 4),
            "kelly": round(a.kelly, 4),
            "legs": [{"match": l.match, "market": l.market,
                      "selection": l.selection,
                      "prob": round(l.prob(blend), 4), "odds": l.book_odds}
                     for l in a.legs],
        }
    return {
        "legs_considered": sug.legs_considered,
        "value_accas": [one(a) for a in sug.value_accas],
        "safe_acca": one(sug.safe_acca) if sug.safe_acca else None,
    }


def cmd_backtest(args: argparse.Namespace) -> int:
    if getattr(args, "sport", "football") in ("nhl", "nba"):
        # снимочный бэктест линий NHL/NBA (line_backtest) — без CSV истории
        _load_dotenv()
        from . import line_backtest, journal
        db = journal.connect(args.db or journal.DEFAULT_DB)
        rep = line_backtest.run(db, days=args.days, sport=args.sport,
                                min_ev=args.min_ev)
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str)
              if args.json else line_backtest.render(rep))
        return 0
    if not args.input:
        print("для футбола нужны CSV истории (input); "
              "для NHL/NBA: python -m footy backtest --sport nhl --days 30")
        return 2
    matches = _load_history(args.input, args)
    ctx = MatchContext(use_xg=False)
    if args.model == "ratings":
        hl, pg = _ratings_params(args)
        _apply_profile(args, ctx)
    else:
        hl, pg = 365.0, 5.0
    res = bt.run_backtest(
        matches,
        min_ev=args.min_ev,
        min_matches=args.min_matches,
        form_window=args.form_window,
        ctx=ctx,
        stake=args.stake,
        bankroll=args.bankroll or 1000.0,
        kelly_frac=args.kelly_frac,
        model=args.model, half_life_days=hl, prior_games=pg,
        blend=args.blend or 0.0,
    )
    if args.json:
        print(json.dumps({
            "model": res.model,
            "logloss": {"n": res.ll_n,
                        "model": round(res.model_logloss, 5) if res.ll_n else None,
                        "market": round(res.market_logloss, 5) if res.ll_n else None},
            "matches_seen": res.matches_seen, "bets": res.bets,
            "staked": round(res.staked, 2), "profit": round(res.profit, 2),
            "roi": round(res.roi, 4), "hit_rate": round(res.hit_rate, 4),
            "final_bankroll": res.final_bankroll,
            "clv_n": res.clv_n, "mean_clv": round(res.mean_clv, 4),
            "clv_beat_rate": round(res.clv_beat_rate, 4),
            "by_market": {k: {kk: round(vv, 3) for kk, vv in v.items()}
                          for k, v in res.by_market.items()},
        }, ensure_ascii=False, indent=2))
    else:
        print(report.render_backtest(res))
    return 0


def cmd_round(args: argparse.Namespace) -> int:
    _load_dotenv()
    kwargs = {}
    if args.season:
        kwargs["season"] = args.season
    provider = get_provider(args.provider, **kwargs)
    fixtures = provider.competition_matches(
        competition=args.competition,
        matchday=args.matchday,
        date_from=args.date_from,
        date_to=args.date_to,
    )
    if args.status:
        fixtures = [f for f in fixtures if f.get("status") in args.status.split(",")]

    odds_map = None
    if args.odds:
        with open(args.odds, "r", encoding="utf-8") as f:
            raw = json.load(f)
        odds_map = {ra._odds_key(*k.split(" vs ")): v for k, v in raw.items()} \
            if raw and " vs " in next(iter(raw)) else \
            {ra._odds_key(*k.split("|")): v for k, v in raw.items()}
    elif args.live_odds:
        events = _live_events(args.competition, args.odds_mode)
        odds_map = {ra._odds_key(e.home, e.away): e.odds for e in events if e.odds}
        print(f"Кэфы The Odds API ({args.odds_mode}): {len(odds_map)} матчей")

    league = LeagueContext(home_goals=args.league_home, away_goals=args.league_away)
    ctx = MatchContext()
    _apply_profile(args, ctx)
    result = ra.analyze_round(provider, fixtures, league=league, ctx=ctx,
                              last=args.last, odds_map=odds_map,
                              competition=args.competition)
    print(ra.render_round(result, top=args.top, bankroll=args.bankroll))
    if args.acca and result.top_value:
        legs = acc.legs_from_value_bets(result.top_value)
        sug = acc.build_accumulators(legs, max_legs=args.max_legs,
                                     min_leg_ev=0.0)
        print()
        print(acc.render_accumulators(sug, bankroll=args.bankroll))
    if args.acca_prob:
        legs = [acc.best_prob_leg(f"{s.home} — {s.away}", s.report,
                                  min_prob=args.min_prob)
                for s in result.summaries if not s.error]
        legs = [l for l in legs if l is not None]
        accas, considered = acc.build_prob_accumulators(
            legs, max_legs=args.max_legs, min_leg_prob=args.min_prob)
        print()
        print(acc.render_prob_accumulators(accas, considered,
                                           bankroll=args.bankroll))
    return 0


def _add_history_opts(sp: argparse.ArgumentParser) -> None:
    """Опции загрузки истории и рейтинговой модели."""
    sp.add_argument("--odds-source", choices=sorted(bt.ODDS_SOURCES),
                    default="b365",
                    help="чьи кэфы из CSV брать: b365 | avg | max (лучший "
                         "среди контор) | pinnacle")
    sp.add_argument("--half-life", type=float, default=None,
                    help="полураспад веса матча в днях для рейтинга (деф. 365)")
    sp.add_argument("--prior-games", type=float, default=None,
                    help="псевдо-матчи средней силы (регуляризация, деф. 5)")


def build_parser() -> argparse.ArgumentParser:
    # общие опции доступны и до, и после подкоманды. default=SUPPRESS не даёт
    # сабпарсеру затереть значение, заданное перед подкомандой; дефолты
    # проставляются бэкфиллом в main().
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true",
                        default=argparse.SUPPRESS, help="вывод в JSON")
    common.add_argument("--bankroll", type=float, default=argparse.SUPPRESS,
                        help="размер банка для расчёта суммы ставки")
    common.add_argument("--blend", type=float, default=argparse.SUPPRESS,
                        help="вес рынка для бленда вероятностей [0..1], напр. 0.4 "
                             "(точнее как точечная оценка; value — по модели)")

    p = argparse.ArgumentParser(
        prog="footy",
        parents=[common],
        description="Статистический анализ футбольных матчей и поиск value-ставок.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("demo", parents=[common],
                        help="разбор демо-матча (без API и интернета)")
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("predict", parents=[common],
                        help="разбор матча из JSON-файла")
    sp.add_argument("input", help="путь к JSON с описанием матча")
    sp.add_argument("--ratings", default=None,
                    help="история лиги (JSON/CSV, маска или через запятую) "
                         "для приора силы команд")
    _add_history_opts(sp)
    sp.add_argument("--prior-weight", type=float, default=None,
                    help="вес приора силы в бленде с формой [0..1] (деф. 0.5)")
    sp.add_argument("--profile", default=None,
                    help="путь к профилю калибровки (автоприменение)")
    sp.add_argument("--no-profile", action="store_true",
                    help="игнорировать профиль калибровки")
    sp.set_defaults(func=cmd_predict)

    sp = sub.add_parser("fetch", parents=[common],
                        help="загрузить форму команд через API и разобрать")
    sp.add_argument("--home", required=True, help="команда хозяев")
    sp.add_argument("--away", required=True, help="команда гостей")
    sp.add_argument("--provider", default="football-data",
                    help="football-data | api-football")
    sp.add_argument("--last", type=int, default=8, help="сколько последних матчей")
    sp.add_argument("--season", type=int, default=None, help="сезон (API-Football)")
    sp.add_argument("--odds", default=None, help="JSON с коэффициентами (опционально)")
    sp.add_argument("--competition", default="CL",
                    help="турнир для --live-odds (CL, PL/E0, PD/SP1, ...)")
    sp.add_argument("--live-odds", action="store_true",
                    help="подтянуть кэфы из The Odds API (нужен ODDS_API_KEY)")
    sp.add_argument("--odds-mode", default="best",
                    help="best (лучший среди контор) | avg | ключ конторы "
                         "(pinnacle, bet365, ...)")
    sp.add_argument("--league-home", type=float, default=1.50)
    sp.add_argument("--league-away", type=float, default=1.15)
    sp.add_argument("--home-mult", type=float, default=1.0,
                    help="ручная поправка к голам хозяев (травмы/мотивация)")
    sp.add_argument("--away-mult", type=float, default=1.0,
                    help="ручная поправка к голам гостей")
    sp.add_argument("--with-xg", action="store_true",
                    help="подтянуть xG по каждому матчу (API-Football, ест лимит)")
    sp.add_argument("--injuries", action="store_true",
                    help="учесть травмы автоматически (API-Football)")
    sp.add_argument("--ratings", default=None,
                    help="история лиги (JSON/CSV, маска или через запятую) "
                         "для приора силы команд")
    _add_history_opts(sp)
    sp.add_argument("--prior-weight", type=float, default=None,
                    help="вес приора силы в бленде с формой [0..1] (деф. 0.5)")
    sp.add_argument("--profile", default=None,
                    help="путь к профилю калибровки (автоприменение)")
    sp.add_argument("--no-profile", action="store_true",
                    help="игнорировать профиль калибровки")
    sp.set_defaults(func=cmd_fetch)

    # ---- backtest ----
    sp = sub.add_parser("backtest", parents=[common],
                        help="проверить стратегию на исторических данных "
                             "(футбол по CSV; --sport nhl|nba — снимочный бэктест линий)")
    sp.add_argument("input", nargs="*",
                    help="CSV (football-data.co.uk) / JSON с историей; можно "
                         "несколько файлов или маску 'hist/E0_*.csv' "
                         "(для --sport nhl|nba не нужен)")
    sp.add_argument("--sport", choices=["football", "nhl", "nba"], default="football",
                    help="nhl|nba: бэктест по снимкам линий (Pinnacle vs Пари)")
    sp.add_argument("--days", type=int, default=30,
                    help="период снимков для --sport nhl|nba (деф. 30)")
    sp.add_argument("--db", default=None, help="путь к SQLite для --sport nhl|nba")
    _add_history_opts(sp)
    sp.add_argument("--min-ev", type=float, default=0.03,
                    help="порог матожидания для ставки (0.03 = +3%)")
    sp.add_argument("--min-matches", type=int, default=4,
                    help="минимум матчей истории у команды для прогноза")
    sp.add_argument("--form-window", type=int, default=10,
                    help="сколько последних матчей держать в форме")
    sp.add_argument("--model", choices=["ratings", "form"], default="ratings",
                    help="ratings — сила по всей истории (точнее), form — "
                         "последние матчи")
    sp.add_argument("--profile", default=None,
                    help="путь к профилю калибровки (автоприменение)")
    sp.add_argument("--no-profile", action="store_true",
                    help="игнорировать профиль калибровки")
    sp.add_argument("--stake", choices=["flat", "kelly"], default="flat",
                    help="режим ставок: фикс 1 ед. или дробный Келли")
    sp.add_argument("--kelly-frac", type=float, default=0.25,
                    help="доля Келли (0.25 = четверть)")
    sp.set_defaults(func=cmd_backtest)

    # ---- round ----
    sp = sub.add_parser("round", parents=[common],
                        help="разбор целого тура ЛЧ + топ value-ставок")
    sp.add_argument("--matchday", type=int, default=None, help="номер тура")
    sp.add_argument("--date-from", default=None, help="дата с (YYYY-MM-DD)")
    sp.add_argument("--date-to", default=None, help="дата по (YYYY-MM-DD)")
    sp.add_argument("--competition", default="CL", help="код турнира (CL = ЛЧ)")
    sp.add_argument("--provider", default="football-data")
    sp.add_argument("--season", type=int, default=None)
    sp.add_argument("--last", type=int, default=8)
    sp.add_argument("--status", default=None,
                    help="фильтр статуса, напр. SCHEDULED,TIMED")
    sp.add_argument("--odds", default=None,
                    help="JSON коэффициентов по матчам (ключ 'Home vs Away')")
    sp.add_argument("--live-odds", action="store_true",
                    help="подтянуть кэфы из The Odds API (нужен ODDS_API_KEY)")
    sp.add_argument("--odds-mode", default="best",
                    help="best (лучший среди контор) | avg | ключ конторы "
                         "(pinnacle, bet365, ...)")
    sp.add_argument("--top", type=int, default=10, help="сколько топ value показать")
    sp.add_argument("--league-home", type=float, default=1.50)
    sp.add_argument("--league-away", type=float, default=1.15)
    sp.add_argument("--acca", action="store_true",
                    help="предложить value-экспрессы из топ-ставок тура")
    sp.add_argument("--acca-prob", action="store_true",
                    help="предложить экспрессы с макс. вероятностью захода")
    sp.add_argument("--min-prob", type=float, default=0.60,
                    help="мин. вероятность ноги для --acca-prob")
    sp.add_argument("--max-legs", type=int, default=4,
                    help="максимум ног в экспрессе")
    sp.add_argument("--profile", default=None,
                    help="путь к профилю калибровки (автоприменение)")
    sp.add_argument("--no-profile", action="store_true",
                    help="игнорировать профиль калибровки")
    sp.set_defaults(func=cmd_round)

    # ---- odds (линия из The Odds API) ----
    sp = sub.add_parser("odds", parents=[common],
                        help="текущая линия турнира из The Odds API")
    sp.add_argument("--competition", default="CL",
                    help="CL, EL, PL/E0, PD/SP1, BL1/D1, SA/I1, FL1/F1, ... "
                         "или ключ soccer_*")
    sp.add_argument("--mode", default="best",
                    help="best | avg | ключ конторы (pinnacle, bet365, ...)")
    sp.add_argument("--save", default=None,
                    help="сохранить в JSON для round --odds")
    sp.set_defaults(func=cmd_odds)

    # ---- serve / bot / download ----
    sp = sub.add_parser("serve", parents=[common],
                        help="локальный веб-интерфейс (http://127.0.0.1:8050)")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8050)
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("bot", parents=[common],
                        help="Telegram-бот (нужен TELEGRAM_BOT_TOKEN)")
    sp.set_defaults(func=cmd_bot)

    sp = sub.add_parser("miniapp", parents=[common],
                        help="мини-апп «песочница» для бота (http://127.0.0.1:8060, наружу — через HTTPS)")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8060)
    sp.set_defaults(func=cmd_miniapp)

    sp = sub.add_parser("real-bet", parents=[common],
                        help="журнал реальных ставок: add / list / settle / stats (только real_bets)")
    sp.add_argument("action", choices=["add", "list", "settle", "stats"])
    sp.add_argument("--status", default=None, choices=["open", "won", "lost", "void"],
                    help="list: фильтр по исходу")
    sp.add_argument("id", nargs="?", default=None, help="settle: ID записи real_bets")
    sp.add_argument("--date", default=None, help="дата матча ГГГГ-ММ-ДД (деф. сегодня)")
    sp.add_argument("--sport", default=None, help="nhl | nba | football (фильтр в stats)")
    sp.add_argument("--match", default=None, help="матч: «Home vs Away»")
    sp.add_argument("--market", default=None, help="totals | ml | spreads | team ...")
    sp.add_argument("--side", default=None, help="over | under | home | away ...")
    sp.add_argument("--point", default=None, help="линия: 6.5, +1.5 и т.п.")
    sp.add_argument("--stake-pct", default=None,
                    help="размер ставки: 0.5%% или 0.5 (в %% банка) либо доля 0.005")
    sp.add_argument("--odds", type=float, default=None, help="кэф букмекера")
    sp.add_argument("--fair-prob", default=None,
                    help="вероятность модели: 54%% или 0.54 (EV посчитается сам)")
    sp.add_argument("--ev", type=float, default=None, help="ручной EV, если без fair_prob")
    sp.add_argument("--result", default=None,
                    help="won | lost | void | open (или 1 / 0 / 0.5)")
    sp.add_argument("--note", default=None)
    sp.add_argument("--closing", type=float, default=None,
                    help="settle: финальный кэф Pinnacle вручную (CLV посчитается сам)")
    sp.add_argument("--no-input", action="store_true",
                    help="не спрашивать интерактивно, только флаги")
    sp.add_argument("--days", type=int, default=90,
                    help="stats: период в днях (0 = за всё время, деф. 90)")
    sp.add_argument("--merge-points", action="store_true",
                    help="stats: объединять тоталы/форы разных линий в один когорт")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_real_bet)

    sp = sub.add_parser("clv-report", parents=[common],
                        help="CLV реальных ставок против закрытия Pinnacle: "
                             "средний, % положительных, когорты")
    sp.add_argument("--days", type=int, default=30,
                    help="период в днях (0 = за всё время, деф. 30)")
    sp.add_argument("--sport", default=None, help="nhl | nba | football")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_clv_report)

    sp = sub.add_parser("shadow-report", parents=[common],
                        help="shadow-ставки (stake=0): советы «можно»/EV ниже "
                             "порога валуя — winrate и CLV без P&L")
    sp.add_argument("--days", type=int, default=7,
                    help="период в днях (0 = за всё время, деф. 7)")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_shadow_report)

    sp = sub.add_parser("pattern-report", parents=[common],
                        help="рабочие паттерны (market, side) советов «можно»: "
                             "winrate≥60%, кэф≥1.3, n≥5 — аналитика для отбора")
    sp.add_argument("--days", type=int, default=7, help="период в днях (деф. 7)")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_pattern_report)

    sp = sub.add_parser("funnel-report", parents=[common],
                        help="воронка отбора: статистика тени по (sport, market, "
                             "side) + статус гейта (approved/toxic/insufficient)")
    sp.add_argument("--days", type=int, default=30, help="окно статистики (деф. 30)")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_funnel_report)

    sp = sub.add_parser("snapshot-all", parents=[common],
                        help="плановые снимки линий NHL/NBA/футбола "
                             "(фикс 21:00 МСК + динамик за 1–3 ч до матча)")
    sp.add_argument("--sport", default="all",
                    help="all | nhl | nba | khl | football; можно список: nhl,nba")
    sp.add_argument("--window", type=float, default=36.0,
                    help="снимать матчи, начинающиеся в ближайшие N часов")
    sp.add_argument("--extra-full", action="store_true",
                    help="ручной override: полное периодное покрытие (тотал/фора "
                         "p1 NHL, h1 NBA) для всех матчей, как в фикс 21:00 МСК; "
                         "тратит ~4 кредита/матч NHL и ~2/матч NBA")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_snapshot_all)

    sp = sub.add_parser("snapshot-scheduler", parents=[common],
                        help="динамический снимок: snapshot-all --sport nhl,nba "
                             "--window 3, только если есть матчи через 1–3 ч")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_snapshot_scheduler)

    sp = sub.add_parser("auto-audit", parents=[common],
                        help="аудит модели по CLV real_bets + рекомендации "
                             "(без авто-ставок); --send — в Telegram")
    sp.add_argument("--days", type=int, default=30)
    sp.add_argument("--send", action="store_true", help="отправить в Telegram")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_auto_audit)

    sp = sub.add_parser("recalibrate", parents=[common],
                        help="калибровка модельных вероятностей по real_bets "
                             "(Platt, защиты от малой выборки)")
    sp.add_argument("--sport", default=None, choices=["nhl", "nba", "khl"])
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_recalibrate)

    sp = sub.add_parser("find-patterns", parents=[common],
                        help="паттерны real_bets: факт−модель по когортам (n≥30)")
    sp.add_argument("--days", type=int, default=90)
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_find_patterns)

    sp = sub.add_parser("exposure", parents=[common],
                        help="дневная экспозиция с учётом корреляции ставок "
                             "(риск-слой): сумма, эффективная, % банка, лимит")
    sp.add_argument("--date", default=None, help="день YYYY-MM-DD (деф. сегодня МСК)")
    sp.add_argument("--source", default="real", choices=["real", "vbank"],
                    help="real_bets (деф.) или ноги песочницы/банка")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_exposure)

    sp = sub.add_parser("mc", parents=[common],
                        help="Монте-Карло банка: P(разорение), медиана/перцентили, "
                             "просадка по когортам из БД (0 запросов к API)")
    sp.add_argument("--days", type=int, default=200, help="горизонт в днях (×5 ставок/день)")
    sp.add_argument("--bank", type=float, default=20000.0)
    sp.add_argument("--cohort", default=None, help="фильтр когорты по подстроке (totals)")
    sp.add_argument("--source", default="real", choices=["real", "vbank"])
    sp.add_argument("--runs", type=int, default=10000)
    sp.add_argument("--daily-stop", action="store_true",
                    help="2 луза подряд — пропуск оставшихся ставок дня")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_mc)

    sp = sub.add_parser("combo", parents=[common],
                        help="экспрессы из периодных ног NHL: joint-вероятность "
                             "с корреляцией, ≤3 ног, стейк 0.5–1% банка")
    sp.add_argument("--sport", default="nhl", choices=["nhl"])
    sp.add_argument("--window", type=int, default=8, help="rolling-окно матчей")
    sp.add_argument("--max-legs", type=int, default=3)
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_combo)

    sp = sub.add_parser("model-audit", parents=[common],
                        help="прозрачность: входные данные модели + аудит "
                             "(reliability, CLV, рекомендации, калибровка)")
    sp.add_argument("--days", type=int, default=30)
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_model_audit)

    sp = sub.add_parser("preliminary", parents=[common],
                        help="предварительные ставки: ноги модели ≥68% после "
                             "фикс-снимка 21:00 МСК + обновление за 1–2 ч")
    sp.add_argument("--sport", choices=["nhl", "nba", "football"], default=None)
    sp.add_argument("--min-prob", type=float, default=0.68)
    sp.add_argument("--hours-before", type=float, default=None,
                    help="только матчи со стартом через (N-1)…N часов")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_preliminary)

    sp = sub.add_parser("itb-reference", parents=[common],
                        help="справка «Периодные рынки (тотал/ИТБ/фора)» NHL/NBA/футбол: "
                             "модель + цены, EV, фичи (только чтение БД)")
    sp.add_argument("--sport", choices=["nhl", "nba", "football", "all"],
                    default="nhl")
    sp.add_argument("--value-only", action="store_true",
                    help="только линии с EV >= +1%")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_itb_reference)

    sp = sub.add_parser("feature-validate", parents=[common],
                        help="валидация shadow-фич на всех исходах: "
                             "Brier/logloss модели без/с фичей, вердикт")
    sp.add_argument("--sport", choices=["nhl"], default="nhl")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_feature_validate)

    sp = sub.add_parser("evening-settle", parents=[common],
                        help="вечерний settle-прогон: grade советов, расчёт "
                             "real_bets по счёту, needs_manual для ненайденных")
    sp.add_argument("--date", default=None, help="день YYYY-MM-DD (деф. вчера по МСК)")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_evening_settle)

    sp = sub.add_parser("morning-report", parents=[common],
                        help="отчёт за вчера: winrate, CLV, топ-3 промаха/захода")
    sp.add_argument("--date", default=None, help="день YYYY-MM-DD (деф. вчера по МСК)")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_morning_report)

    sp = sub.add_parser("review", parents=[common],
                        help="разбор: калибровка, аудит, почему не зашло, блок-лист сегментов, лимиты")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_review)

    sp = sub.add_parser("sandbox", parents=[common],
                        help="песочница: report / journal / grant / revoke / access / events / bet / settle")
    sp.add_argument("action", choices=["report", "journal", "grant", "revoke", "access", "events", "bet", "settle", "lab"])
    sp.add_argument("--uid", default=None)
    sp.add_argument("--name", default=None)
    sp.add_argument("--text", default=None, help="events: фильтр по названию (и показать рынки)")
    sp.add_argument("--legs", default=None, help="bet: id:ключ через запятую")
    sp.add_argument("--stake", type=float, default=100)
    sp.add_argument("--days", type=int, default=30)
    sp.add_argument("--limit", type=int, default=15)
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_sandbox)

    sp = sub.add_parser("tips-journal", parents=[common],
                        help="журнал всех советов модели и зашедших событий песочницы")
    sp.add_argument("--daily", action="store_true",
                    help="дневной реестр реальных результатов: P&L по NHL/NBA/футболу")
    sp.add_argument("--days", type=int, default=30, help="период сводки советов (деф. 30 дней)")
    sp.add_argument("--limit", type=int, default=15, help="сколько последних записей показать")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_tips_journal)

    sp = sub.add_parser("journal", parents=[common],
                        help="журнал прогнозов: run — снимок+результаты, report — метрики")
    sp.add_argument("action", choices=["run", "report", "books", "calibrate"])
    sp.add_argument("--comps", default=None,
                    help="турниры через запятую (деф. CL,PL,PD,BL1,SA,FL1)")
    sp.add_argument("--window", type=float, default=36.0,
                    help="снимать матчи, начинающиеся в ближайшие N часов")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_journal)

    sp = sub.add_parser("picks", parents=[common],
                        help="архив советов и ставок: report / grade / cards / user / add")
    sp.add_argument("action", choices=["report", "grade", "cards", "user", "add", "paper"])
    sp.add_argument("--text", default=None, help="ставка: «Команда - Команда: ставка кэф»")
    sp.add_argument("--prob", type=float, default=None)
    sp.add_argument("--kickoff", default="", help="ISO-время или дата матча")
    sp.add_argument("--book", default="")
    sp.add_argument("--status", default="VALUE", choices=["VALUE", "PLAY", "LEAN", "COMBO"])
    sp.add_argument("--sport", default="football", choices=["football", "hockey", "basketball"])
    sp.add_argument("--days", type=int, default=None, help="отчёт за последние N дней")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_picks)

    sp = sub.add_parser("elo", parents=[common],
                        help="свой Elo для лиг вне Европы: подбор и проверка на истории")
    sp.set_defaults(func=cmd_elo)

    sp = sub.add_parser("tune", parents=[common],
                        help="подбор настроек модели по каждой лиге на её истории (walk-forward)")
    sp.set_defaults(func=cmd_tune)

    sp = sub.add_parser("weights", parents=[common],
                        help="веса оценки footy (линия/модель/Elo) по журналу")
    sp.add_argument("--save", action="store_true", help="записать hist/weights.json")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_weights)

    sp = sub.add_parser("watch", parents=[common],
                        help="сигнал: кэф Пари дорос до честного по разобранным матчам (бесплатно)")
    sp.add_argument("--dry-run", dest="dry_run", action="store_true")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_watch)

    sp = sub.add_parser("backup", parents=[common],
                        help="зашифрованная копия footy.db с проверкой восстановлением")
    sp.add_argument("--db", default=None)
    sp.add_argument("--dir", default=None, help="куда класть копии (деф. /opt/footy/backups)")
    sp.add_argument("--verify", default=None, help="только проверить готовую копию")
    sp.set_defaults(func=cmd_backup)

    sp = sub.add_parser("moves", parents=[common],
                        help="снимок линии Пари и движение кэфов с первого снимка (бесплатно)")
    sp.add_argument("--min-pp", dest="min_pp", type=float, default=4.0)
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_moves)

    sp = sub.add_parser("today", parents=[common],
                        help="валуи на сегодня: будущие матчи НХЛ/НБА (EV, кэф, размер ставки)")
    sp.add_argument("--min-ev", dest="min_ev", type=float, default=0.03)
    sp.add_argument("--limit", type=int, default=10)
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_today)

    sp = sub.add_parser("stats", parents=[common],
                        help="когортный аудит: спорт × рынок за 90 дней (win rate, ROI)")
    sp.add_argument("--sport", required=True, help="football | hockey | basketball")
    sp.add_argument("--market", required=True,
                    help="totals | spread | outcome | team | ml | combo ...")
    sp.add_argument("--days", type=int, default=90)
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("daily-alerts", parents=[common],
                        help="утренние алерты с валуями в Telegram (09:00 МСК)")
    sp.add_argument("--dry-run", action="store_true", help="только показать текст")
    sp.add_argument("--place", action="store_true",
                    help="записать виртуальные ставки контура (source='value')")
    sp.add_argument("--no-journal", action="store_true",
                    help="без блока итогов журнала советов (и без picks.grade)")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_daily_alerts)

    sp = sub.add_parser("nhl-journal", parents=[common],
                        help="журнал NHL: run — итоги (+снимок), report — метрики и CLV")
    sp.add_argument("action", choices=["run", "report"])
    sp.add_argument("--snapshot", action="store_true",
                    help="снять линию по матчам окна (3 кредита The Odds API)")
    sp.add_argument("--window", type=float, default=30.0,
                    help="матчи, начинающиеся в ближайшие N часов")
    sp.add_argument("--light", action="store_true",
                    help="лёгкий снимок: только ML/totals/spreads, без периодных/ИТБ")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_nhl_journal)

    sp = sub.add_parser("nhl-injury", parents=[common],
                        help="флаги травм НХЛ (star_out): add/list/rm; --star — топ-бомбардир")
    sp.add_argument("action", choices=["add", "list", "rm"])
    sp.add_argument("--team", default=None)
    sp.add_argument("--player", default=None)
    sp.add_argument("--status", default="out", choices=["out", "ir", "day-to-day"])
    sp.add_argument("--star", action="store_true", help="это топ-1 бомбардир команды")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_nhl_injury)

    sp = sub.add_parser("sgp-nhl", parents=[common],
                        help="SGP НХЛ: совместная вероятность ног одного матча (корреляция через счёт+ОТ)")
    sp.add_argument("home")
    sp.add_argument("away")
    sp.add_argument("--pick", action="append", required=True,
                    help="нога в виде ключей: ml:home, totals:over:5.5, spreads:away:1.5, "
                         "reg1x2:draw, regdc:X2, regtot:under:4.5, team:home:over:2.5")
    sp.add_argument("--odds", type=float, default=None, help="кэф комбо у букмекера")
    sp.set_defaults(func=cmd_sgp_us, sport="nhl")

    sp = sub.add_parser("sgp-nba", parents=[common],
                        help="SGP НБА: совместная вероятность ног одного матча (модель независима)")
    sp.add_argument("home")
    sp.add_argument("away")
    sp.add_argument("--pick", action="append", required=True,
                    help="нога в виде ключей: ml:home, spreads:away:5.5, totals:over:220.5, "
                         "team:home:over:115.5")
    sp.add_argument("--odds", type=float, default=None, help="кэф комбо у букмекера")
    sp.set_defaults(func=cmd_sgp_us, sport="nba")

    sp = sub.add_parser("import-archive", parents=[common],
                        help="импорт текстовой выгрузки ТГ-бота (советы/итоги) в архив picks")
    sp.add_argument("file", help="файл с выгрузкой переписки")
    sp.add_argument("--dry-run", action="store_true", help="только посчитать, не вливать")
    sp.add_argument("--db", default=None)
    sp.set_defaults(func=cmd_import_archive)

    sp = sub.add_parser("nba-journal", parents=[common],
                        help="журнал NBA: run — итоги (+снимок), report — метрики и CLV")
    sp.add_argument("action", choices=["run", "report"])
    sp.add_argument("--snapshot", action="store_true",
                    help="снять линию по матчам окна (3 кредита The Odds API)")
    sp.add_argument("--window", type=float, default=30.0,
                    help="матчи, начинающиеся в ближайшие N часов")
    sp.add_argument("--light", action="store_true",
                    help="лёгкий снимок: только ML/totals/spreads, без половин/четвертей/ИТБ")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_nba_journal)

    sp = sub.add_parser("express", parents=[common],
                        help="value-экспрессы (2–3 ноги, EV ≥6%%) или макс. шанс захода для футбола")
    sp.add_argument("--sport", default=None, choices=["nhl", "nba", "football"],
                    help="nhl / nba — институциональные value-экспрессы из валуев дня")
    sp.add_argument("--max-legs", type=int, default=3,
                    help="максимум событий в экспрессе: 2 или 3 (4+ запрещены)")
    sp.add_argument("--min-leg-ev", type=float, default=0.04,
                    help="минимальный индивидуальный EV каждой ноги (деф. 0.04 = 4%%)")
    sp.add_argument("--min-combined-ev", type=float, default=None,
                    help="минимальный комбинированный EV экспресса (деф. 0.06 = 6%%)")
    sp.add_argument("--limit", type=int, default=20,
                    help="сколько строк таблицы показать")
    sp.add_argument("--place", action="store_true",
                    help="записать топ-экспрессы в купоны контура value")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.add_argument("--competition", default="ALL",
                    help="футбол: ALL (ЛЧ + топ-5) или код турнира")
    sp.add_argument("--hours", type=float, default=48.0,
                    help="футбол: матчи, начинающиеся в ближайшие N часов")
    sp.add_argument("--min-prob", type=float, default=0.60,
                    help="футбол: минимальная вероятность ноги")
    sp.add_argument("--target", type=float, default=None,
                    help="футбол: целевой кэф (напр. 3 или 5): макс. шанс при кэфе ≥ цели")
    sp.set_defaults(func=cmd_express)

    sp = sub.add_parser("digest", parents=[common],
                        help="утренняя рассылка: итоги вчера + ставки и экспрессы дня")
    sp.add_argument("--dry-run", action="store_true",
                    help="только показать текст, не отправлять")
    sp.add_argument("--with-odds", action="store_true",
                    help="с подборкой дня (тратит кредиты The Odds API)")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_digest)

    sp = sub.add_parser("tips", parents=[common],
                        help="консенсус проверенных каперов, сверенный с линией")
    sp.add_argument("--config", default=None,
                    help="путь к конфигу фильтра (деф. tipsters_config.json)")
    sp.set_defaults(func=cmd_tips)

    sp = sub.add_parser("alerts", parents=[common],
                        help="уведомления за час до матчей с разбором (для таймера)")
    sp.add_argument("--dry-run", action="store_true",
                    help="только показать текст, не отправлять (матч всё равно "
                         "помечается как разобранный)")
    sp.add_argument("--db", default=None, help="путь к SQLite (деф. footy.db)")
    sp.set_defaults(func=cmd_alerts)

    sp = sub.add_parser("download", parents=[common],
                        help="скачать историю лиг с football-data.co.uk в hist/")
    sp.add_argument("--leagues", default=None,
                    help="коды через запятую (PL,PD или E0,SP1); деф. — все")
    sp.add_argument("--seasons", type=int, default=4,
                    help="сколько последних сезонов (вкл. текущий)")
    sp.add_argument("--dir", default="hist")
    sp.set_defaults(func=cmd_download)

    # ---- calibrate ----
    sp = sub.add_parser("calibrate", parents=[common],
                        help="подобрать точные параметры модели по истории")
    sp.add_argument("input", nargs="+",
                    help="CSV (football-data.co.uk) / JSON с историей; можно "
                         "несколько файлов или маску 'hist/E0_*.csv'")
    _add_history_opts(sp)
    sp.add_argument("--model", choices=["ratings", "form"], default="ratings",
                    help="какую модель калибровать (деф. ratings)")
    sp.add_argument("--metric", choices=["logloss", "brier"], default="logloss",
                    help="метрика точности для отбора (меньше — лучше)")
    sp.add_argument("--min-matches", type=int, default=4,
                    help="минимум матчей истории у команды для прогноза")
    sp.add_argument("--form-window", type=int, default=10,
                    help="сколько последних матчей держать в форме")
    sp.add_argument("--top", type=int, default=8,
                    help="сколько лучших наборов параметров показать")
    sp.add_argument("--save", action="store_true",
                    help="сохранить лучшие параметры в профиль калибровки")
    sp.add_argument("--profile", default=None,
                    help=f"путь к профилю (деф. {prof.DEFAULT_PATH})")
    sp.set_defaults(func=cmd_calibrate)

    # ---- rate ----
    sp = sub.add_parser("rate", parents=[common],
                        help="рейтинг силы команд по истории лиги")
    sp.add_argument("input", nargs="+",
                    help="CSV (football-data.co.uk) / JSON с историей; можно "
                         "несколько файлов или маску 'hist/E0_*.csv'")
    _add_history_opts(sp)
    sp.add_argument("--top", type=int, default=20,
                    help="сколько команд показать")
    sp.set_defaults(func=cmd_rate)

    # ---- sgp (экспресс внутри матча) ----
    sp = sub.add_parser("sgp", parents=[common],
                        help="экспресс внутри одного матча (учёт корреляции)")
    sp.add_argument("input", help="путь к JSON с описанием матча (как в predict)")
    sp.add_argument("--pick", action="append", required=True,
                    help="исход (повторяй): 1/x/2, 1x/12/x2, btts[_no], "
                         "'over 2.5', 'under 3.5'")
    sp.add_argument("--odds", type=float, default=None,
                    help="кэф букмекера на весь SGP (для расчёта EV)")
    sp.add_argument("--ratings", default=None,
                    help="история лиги (JSON/CSV, маска или через запятую) "
                         "для приора силы команд")
    _add_history_opts(sp)
    sp.add_argument("--prior-weight", type=float, default=None,
                    help="вес приора силы [0..1]")
    sp.add_argument("--profile", default=None,
                    help="путь к профилю калибровки (автоприменение)")
    sp.add_argument("--no-profile", action="store_true",
                    help="игнорировать профиль калибровки")
    sp.set_defaults(func=cmd_sgp)

    # ---- acca (экспрессы) ----
    sp = sub.add_parser("acca", parents=[common],
                        help="собрать экспрессы из слейта матчей (оффлайн)")
    sp.add_argument("input", help="JSON-слейт: список матчей с коэффициентами")
    sp.add_argument("--by-prob", action="store_true",
                    help="экспрессы по вероятности захода (кэфы не нужны)")
    sp.add_argument("--min-prob", type=float, default=0.60,
                    help="мин. вероятность ноги для --by-prob")
    sp.add_argument("--max-legs", type=int, default=4,
                    help="максимум ног в экспрессе")
    sp.add_argument("--min-ev", type=float, default=0.0,
                    help="минимальный EV ноги (0 = только +EV)")
    sp.add_argument("--safe-odds", type=float, default=2.0,
                    help="целевой кэф для «надёжного» экспресса")
    sp.add_argument("--kelly-frac", type=float, default=0.25,
                    help="доля Келли для размера ставки")
    sp.set_defaults(func=cmd_acca)
    return p


def main(argv: Optional[list] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # бэкфилл общих опций (default=SUPPRESS в парсере — см. build_parser)
    args.json = getattr(args, "json", False)
    args.bankroll = getattr(args, "bankroll", None)
    args.blend = getattr(args, "blend", 0.0)
    try:
        return args.func(args)
    except (RuntimeError, LookupError, ValueError, FileNotFoundError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
