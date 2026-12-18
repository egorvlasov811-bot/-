"""Сервисный слой для веба и бота: ближайшие матчи и разбор матча «под ключ».

Собирает в одном месте то, что в CLI делается флагами:
  * форма команд из football-data.org (последние N матчей);
  * рейтинг силы по истории лиги (CSV football-data.co.uk, скачиваются сами);
  * живые кэфы из The Odds API (если задан ODDS_API_KEY);
  * сравнение модели с рынком и value-ставки с честной пометкой.

Всё кэшируется в памяти процесса: бесплатные API жёстко лимитированы.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .ru_names import ru
from . import backtest as bt
from . import ratings as rt
from . import market_model as mm
from . import report, teams
from .analysis import LeagueContext, MatchContext, TeamForm, analyze
from .data import history
from .round_analyzer import _odds_key, lookup_odds
from .data.oddsapi import PROP_MARKETS

HALF_LIFE_DAYS = 365.0
PRIOR_GAMES = 5.0
# турниры для экспресса «по всем»: каждый тянет линию (2 кредита The Odds API,
# кэш 10 минут)
EXPRESS_COMPS = ("CL", "PL", "PD", "BL1", "SA", "FL1")
# турниров нет в бесплатном football-data.org — календарь берём из линии
# The Odds API (2 кредита на запрос, кэш 30 мин), силу команд — из модели ЛЧ
ODDS_ONLY = ("EL", "ECL")
# вне Европы: в football-data.org (бесплатно) их нет — календарь тоже из линии
WORLD = ("BSA", "ARG", "MLS", "LMX", "J1", "CSL")
# где искать матч из купона: сначала бесплатные календари, еврокубки — потом
COUPON_COMPS = EXPRESS_COMPS + ("ELC", "DED", "PPL") + ODDS_ONLY

# доля xG-рейтинга в λ (топ-5 лиг, Understat): walk-forward 2023–2026,
# ~5500 матчей — log-loss 1X2 0.9873 (голы) -> 0.9839 (70% xG), лучше во всех 5
XG_WEIGHT = 0.7

# составы: показываем «ещё не объявлены» за 2 ч, запрашиваем за 75 мин,
# пока их нет — разбор пересчитывается раз в 5 минут
LINEUP_WINDOW_MIN = 120
LINEUP_FETCH_MIN = 75
LINEUP_RECHECK = 300


@dataclass
class Fixture:
    id: int
    competition: str
    home: str
    away: str
    home_id: Optional[int]
    away_id: Optional[int]
    utc: str
    status: str


class _TTLCache:
    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self.data: Dict[tuple, Tuple[float, object]] = {}
        self.lock = threading.Lock()

    def get(self, key: tuple, ttl: float):
        with self.lock:
            hit = self.data.get(key)
        if hit and self.clock() - hit[0] < ttl:
            return hit[1]
        return None

    def put(self, key: tuple, value) -> None:
        with self.lock:
            self.data[key] = (self.clock(), value)


class FootyService:
    def __init__(self, provider=None, odds_provider=None, *,
                 hist_dir: str = history.DEFAULT_DIR, last: int = 8,
                 auto_download: bool = True, seasons: int = 4,
                 clock: Callable[[], float] = time.time,
                 today: Callable[[], date] = date.today):
        self._provider = provider
        self._odds_provider = odds_provider
        self.hist_dir = hist_dir
        self.last = last
        self.auto_download = auto_download
        self.seasons = seasons
        self.today = today
        self.cache = _TTLCache(clock)
        self._lineup_source = None

    # ------------------------------------------------------------ источники
    @property
    def provider(self):
        if self._provider is None:
            from .data import get_provider
            self._provider = get_provider("football-data")
        return self._provider

    @property
    def odds_provider(self):
        """None, если ключа The Odds API нет — тогда работаем без кэфов."""
        if self._odds_provider is None and os.environ.get("ODDS_API_KEY"):
            from .data.oddsapi import OddsApiProvider
            self._odds_provider = OddsApiProvider()
        return self._odds_provider

    # ------------------------------------------------------------ каталог
    def competitions(self) -> List[dict]:
        return [{"code": l.code, "name": l.name, "history": bool(l.csv)}
                for l in history.LEAGUES.values()]

    def upcoming(self, competition: str, days: int = 7) -> List[Fixture]:
        competition = history.league(competition).code
        key = ("fixtures", competition, days)
        hit = self.cache.get(key, 600)
        if hit is not None:
            return hit  # type: ignore[return-value]
        if competition in ODDS_ONLY or competition in WORLD:
            out = self._odds_fixtures(competition, days)
            self.cache.put(key, out)
            return out
        d0 = self.today()
        raw = self.provider.competition_matches(
            competition=competition, date_from=d0.isoformat(),
            date_to=(d0 + timedelta(days=days)).isoformat())
        out = [Fixture(id=m.get("id"), competition=competition,
                       home=m.get("home", ""), away=m.get("away", ""),
                       home_id=m.get("home_id"), away_id=m.get("away_id"),
                       utc=m.get("utcDate", ""), status=m.get("status", ""))
               for m in raw
               if m.get("status") in ("SCHEDULED", "TIMED") and m.get("home")]
        out.sort(key=lambda f: f.utc)
        self.cache.put(key, out)
        return out

    def _odds_fixtures(self, competition: str, days: int) -> List[Fixture]:
        """Календарь турнира из линии The Odds API (для ЛЕ/ЛК)."""
        end = datetime.now(timezone.utc) + timedelta(days=days + 1)
        out = []
        for line in self.odds_map(competition).values():
            ko = line.get("commence") or ""
            try:
                if datetime.fromisoformat(ko.replace("Z", "+00:00")) > end:
                    continue
            except ValueError:
                continue
            eid = line.get("event_id") or ""
            out.append(Fixture(id=int(hashlib.md5(eid.encode()).hexdigest()[:12], 16),
                               competition=competition, home=line["home"], away=line["away"],
                               home_id=None, away_id=None, utc=ko, status="TIMED"))
        out.sort(key=lambda f: f.utc)
        return out

    def find_match(self, home: str, away: str, comps=None) -> Optional[dict]:
        """Разбор матча по названиям команд (можно по-русски) из ближайших
        турниров: «Ливерпуль - Вильярреал» -> analyze(... with_btts, props)."""
        from .coupon import team_score
        best, best_s = None, 0.0
        for code in comps or COUPON_COMPS:
            try:
                fixtures = self.upcoming(code, days=4)
            except Exception:
                continue
            for f in fixtures:
                sh, sa = team_score(home, f.home), team_score(away, f.away)
                # одна команда узнана уверенно, вторая хотя бы похожа
                s = (sh + sa) / 2 if max(sh, sa) >= 0.85 and min(sh, sa) >= 0.5 else 0.0
                if s > best_s:
                    best, best_s = f, s
            if best_s >= 0.9:
                break
        if best is None or best_s < 0.7:
            return None
        return self.analyze_fixture(best, with_btts=True, with_props=True)

    def fixture(self, competition: str, fixture_id: int,
                days: int = 7) -> Optional[Fixture]:
        for f in self.upcoming(competition, days):
            if f.id == fixture_id:
                return f
        return None

    # ------------------------------------------------------------ рейтинг
    def rating_book(self, competition: str) -> Optional[rt.RatingBook]:
        lg = history.league(competition)
        if not lg.csv:
            return None
        key = ("book", lg.code, self.today().isoformat())
        hit = self.cache.get(key, 24 * 3600)
        if hit is not None:
            return hit  # type: ignore[return-value]
        files = history.local_files(lg.code, self.hist_dir)
        if self.auto_download:
            seasons = history.recent_seasons(self.seasons, self.today())
            have = {os.path.basename(f) for f in files}
            current = f"{lg.csv}_{seasons[-1]}.csv"
            stale = current in have and \
                time.time() - os.path.getmtime(
                    os.path.join(self.hist_dir, current)) > 24 * 3600
            if stale or any(f"{lg.csv}_{s}.csv" not in have for s in seasons):
                history.download(lg.code, seasons, self.hist_dir,
                                 today=self.today())
                files = history.local_files(lg.code, self.hist_dir)
        if not files:
            return None
        matches = bt.load_history(files)
        ref = self.today().isoformat()
        from .tune import params as league_params
        hl, pg, _ = league_params(lg.code)    # по лиге, если на её истории точнее
        book = rt.fit_ratings(matches, ref_date=ref,
                              half_life_days=hl,
                              prior_games=pg,
                              prior_means=rt.newcomer_means(matches, ref),
                              normalize=True)
        book.active = rt.active_teams(matches)  # type: ignore[attr-defined]
        self.cache.put(key, book)
        return book

    def euro_model(self, competition: str = "CL"):
        """Межлиговая модель еврокубка (страна × внутренняя лига × ЛЧ)."""
        from . import euro
        key = ("euro", competition, self.today().isoformat())
        hit = self.cache.get(key, 24 * 3600)
        if hit is not None:
            return hit
        cur = history.current_season_start(self.today())
        matches, country = euro.fetch_cl_history(
            self.provider, list(range(cur - 3, cur + 1)), competition)
        domestic = {}
        for csv in euro.COUNTRY_TO_CSV.values():
            book = self.rating_book(csv)
            if book is not None:
                # xG во внутреннем рейтинге: на 414 матчах ЛЧ 0.9129 -> 0.9101
                domestic[csv] = rt.mix_books(book, self.xg_book(csv), XG_WEIGHT)
        model = euro.EuroModel(matches, country, domestic,
                               ref_date=self.today().isoformat())
        try:   # клубы ЛЕ/ЛК без истории еврокубков и без CSV — приор по ClubElo
            ce = self.clubelo()
            model.fit_elo(ce.elo_any)
        except Exception:
            pass
        self.cache.put(key, model)
        return model

    def clubelo(self):
        from .data.clubelo import ClubElo
        if not hasattr(self, "_clubelo"):
            def offline(url):
                raise RuntimeError("offline")
            self._clubelo = ClubElo(self.hist_dir, **({} if self.auto_download
                                                      else {"get": offline}))
        return self._clubelo

    def _elo_1x2(self, code: str, home: str, away: str, total: float,
                 euro_model=None) -> Optional[dict]:
        """Второе мнение ClubElo (в итог не входит — проверяется журналом);
        лиги вне Европы — свой Elo (own_elo.py), ClubElo их не считает."""
        from . import own_elo
        from .data import clubelo
        lg = history.league(code)
        if lg.csv in own_elo.LEAGUES:
            try:
                return own_elo.elo_1x2(lg.csv, home, away, total, self.hist_dir)
            except Exception:
                return None
        try:
            ce = self.clubelo()
            def cc(name):
                if euro_model is None:
                    return clubelo.LEAGUE_CODES.get(code)
                ctry = euro_model.country.get(name)
                if ctry is None:
                    hit = teams.best_match(name, euro_model.country)
                    ctry = euro_model.country.get(hit) if hit else None
                return clubelo.COUNTRY_CODES.get(ctry or "")
            eh, ea = ce.elo(home, cc(home)), ce.elo(away, cc(away))
            # страна известна, но клуба нет в её таблице — ищем по всем
            eh = eh if eh is not None else ce.elo_any(home)
            ea = ea if ea is not None else ce.elo_any(away)
            if eh is None or ea is None:
                return None
            p = clubelo.probs_1x2(eh, ea, total)
            return {"home": round(p["home"], 4), "draw": round(p["draw"], 4),
                    "away": round(p["away"], 4), "elo": [eh, ea]}
        except Exception:
            return None

    def injuries(self):
        from .data.fpl import FplInjuries
        hit = self.cache.get(("fpl",), 3 * 3600)
        if hit is None:
            hit = FplInjuries()
            _ = hit.data
            self.cache.put(("fpl",), hit)
        return hit

    def tips_for(self, home: str, away: str) -> List[dict]:
        """Открытые прогнозы проверенных каперов на матч (кэш 1 час)."""
        hit = self.cache.get(("tips_all",), 3600)
        if hit is None:
            from .tips_service import collect
            try:
                hit, _ = collect(None)
            except Exception:
                hit = []
            self.cache.put(("tips_all",), hit)
        from .tips_service import _pair_match
        out = []
        for c in hit:
            if c.sport != "football":
                continue
            if _pair_match(home, away, [(c.home, c.away, c)]) is not None:
                out.append({"label": c.label, "for": len(c.voices), "against": c.opposed,
                            "confidence": c.confidence})
        return out

    def _ru_snapshot(self, home: str, away: str, kickoff: str, odds: dict) -> dict:
        """Снимок линий в архив + первый снимок дня по каждой конторе."""
        from .data.rusnap import SnapStore
        if not hasattr(self, "_snaps"):
            self._snaps = SnapStore()
        day, out = (kickoff or "")[:10], {}
        try:
            for b, o in (odds or {}).items():
                self._snaps.put(b, home, away, day, o)
                f = self._snaps.first(b, home, away, day)
                if f:
                    out[b] = f[1]
        except Exception:
            return {}
        return out

    @property
    def ru_books(self):
        """Пари/Фонбет (FOOTY_RU_BOOKS, пусто — выключено)."""
        if not hasattr(self, "_ru_books"):
            from .data.rubk import RuBooks
            rb = RuBooks()
            self._ru_books = rb if rb.books else None
        return self._ru_books

    @property
    def lineup_source(self):
        """None без ключа API-Football — тогда составы не смотрим."""
        if self._lineup_source is None and (os.environ.get("API_FOOTBALL_KEY")
                                            or os.environ.get("FOOTY_ESPN_LINEUPS", "1")):
            from .data.lineups import LineupSource
            self._lineup_source = LineupSource()
        return self._lineup_source

    def _lineups(self, home: str, away: str, kickoff: str) -> Optional[dict]:
        """{'confirmed': True, 'home': {...}, 'away': {...}, '_sides': ...},
        {'pending': True} за 2 часа до матча, пока составов нет, иначе None."""
        if not kickoff:
            return None
        try:
            ko = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
        except ValueError:
            return None
        left = (ko - datetime.fromtimestamp(self.cache.clock(), timezone.utc)).total_seconds() / 60
        if not 0 < left <= LINEUP_WINDOW_MIN:
            return None
        src = self.lineup_source
        if src is None:
            return None
        sides = None
        if left <= LINEUP_FETCH_MIN:
            try:
                sides = src.for_match(home, away, kickoff)
            except Exception:
                sides = None
        if sides is None:
            return {"pending": True}
        return {"confirmed": True, "_sides": sides,
                **{k: v.to_dict() for k, v in sides.items()}}

    def xg_book(self, competition: str) -> Optional[rt.RatingBook]:
        """Рейтинг по xG (Understat) для топ-5 лиг; None, если данных нет."""
        from .data import understat
        code = history.league(competition).code
        if code not in understat.LEAGUES:
            return None
        key = ("xgbook", code, self.today().isoformat())
        hit = self.cache.get(key, 24 * 3600)
        if hit is not None:
            return hit or None  # type: ignore[return-value]
        if self.auto_download:
            cur = history.current_season_start(self.today())
            try:
                understat.download(code, list(range(cur - 3, cur + 1)),
                                   self.hist_dir, today=self.today())
            except Exception:
                pass
        files = understat.local_files(code, self.hist_dir)
        book = None
        if files:
            ms = understat.load(files, use_xg=True)
            ref = self.today().isoformat()
            book = rt.fit_ratings(ms, ref_date=ref, half_life_days=HALF_LIFE_DAYS,
                                  prior_games=PRIOR_GAMES,
                                  prior_means=rt.newcomer_means(ms, ref),
                                  normalize=True)
        self.cache.put(key, book or False)
        return book

    def btts_odds(self, sport: str, event_id: str, props: bool = False) -> dict:
        """«Обе забьют» одного матча (1 кредит The Odds API, кэш 30 минут);
        props=True — ещё угловые и карточки Pinnacle (всего 3 кредита)."""
        op = self.odds_provider
        if op is None or not sport or not event_id:
            return {}
        key = ("btts", event_id, props)
        hit = self.cache.get(key, 1800)
        if hit is not None:
            return hit
        markets = "btts," + ",".join(PROP_MARKETS) if props else "btts"
        try:
            out = op.event_market(sport, event_id, markets)
        except Exception:
            out = {}
        self.cache.put(key, out)
        return out

    def count_model(self, competition: str, kind: str):
        """Модель угловых/карточек лиги (кэш на день); None без истории."""
        from . import props
        code = history.league(competition).code
        key = ("count", code, kind, self.today().isoformat())
        hit = self.cache.get(key, 24 * 3600)
        if hit is None:
            try:
                hit = props.league_model(code, kind, self.hist_dir,
                                         self.today().isoformat()) or False
            except Exception:
                hit = False
            self.cache.put(key, hit)
        return hit or None

    def _props(self, d: dict, code: str, home: str, away: str, bt: dict) -> dict:
        """Угловые и карточки: линия Pinnacle (если есть) + модель."""
        from . import props
        out = {}
        for kind in ("corners", "cards"):
            fair = props.fair_lines((bt.get("fair") or {}).get(kind) or {})
            raw = dict(fair)
            if kind == "cards" and fair:     # РФ-конторы считают только жёлтые
                fair = props.yellows_only(fair)
            model = None
            cm = self.count_model(code, kind)
            if cm is not None:
                model = cm.probs(home, away)
            if not fair and not model:
                continue
            out[kind] = {"line": {k: round(v, 4) for k, v in fair.items()},
                         "main": props.main_line(fair) if fair else None,
                         "model": model,
                         "raw": {k: round(v, 4) for k, v in raw.items()},
                         "mean": props.implied_mean(raw) if raw else None,
                         "best": (bt.get("best") or {}).get(kind) or {},
                         "per_book": {b: x.get(kind) for b, x in (bt.get("per_book") or {}).items()
                                      if x.get(kind)}}
        return out

    # ------------------------------------------------------------ кэфы
    def odds_map(self, competition: str, mode: str = "best") -> Dict[str, dict]:
        op = self.odds_provider
        if op is None:
            return {}
        key = ("odds", competition, mode)
        hit = self.cache.get(key, 600)
        if hit is not None:
            return hit  # type: ignore[return-value]
        try:
            events = op.events(competition, mode=mode)
        except Exception:
            return {}
        out = {_odds_key(e.home, e.away): {"best": e.odds, "fair": e.fair,
                                            "avg": e.avg, "books": e.books,
                                            "per_book": e.per_book,
                                            "event_id": e.event_id, "sport": e.sport,
                                            "home": e.home, "away": e.away,
                                            "commence": e.commence}
               for e in events if e.odds}
        self.cache.put(key, out)
        return out

    # ------------------------------------------------------------ разбор
    def _form(self, team, competition: str) -> Optional[TeamForm]:
        try:
            return self.provider.team_form(team, last=self.last,
                                           competition=competition)
        except Exception:
            return None

    def analyze(self, competition: str, home: str, away: str, *,
                home_id: Optional[int] = None, away_id: Optional[int] = None,
                kickoff: str = "", with_odds: bool = True,
                with_btts: bool = False, with_props: bool = False) -> dict:
        lg = history.league(competition)
        key = ("analysis", lg.code, home, away, with_odds, with_btts, with_props)
        hit = self.cache.get(key, 1800)
        if hit is not None and (hit.get("lineups") or {}).get("pending"):
            hit = self.cache.get(key, LINEUP_RECHECK)  # ждём составы — чаще
        if hit is not None:
            return hit  # type: ignore[return-value]

        notes: List[str] = []
        book = self.rating_book(lg.code)
        prior = None
        prior_known = {"home": False, "away": False}
        league_ctx = LeagueContext()
        euro_model = None
        xg_used = False
        if not lg.csv:
            try:
                # ЛЕ/ЛК: своей истории нет — межлиговая модель ЛЧ
                euro_model = self.euro_model("CL" if lg.code in ODDS_ONLY else lg.code)
            except Exception as e:
                notes.append(f"Межлиговый рейтинг недоступен ({e}).")
        if euro_model is not None:
            prior_known = {"home": True, "away": True}
            src_note = {"domestic": "по внутреннему чемпионату × сила страны",
                        "elo": "по рейтингу ClubElo"}
            for side, name in (("home", home), ("away", away)):
                try:
                    elo = self.clubelo().elo_any(name)
                except Exception:
                    elo = None
                src = euro_model.register(name, elo)
                if src is None:
                    prior_known[side] = False
                    notes.append(f"{ru(name)}: нет ни в истории еврокубков, ни в данных "
                                 "лиг, ни в ClubElo — модель по клубу не показываем.")
                elif src in src_note:
                    notes.append(f"{ru(name)}: нет в истории ЛЧ — сила {src_note[src]}.")
            prior = euro_model.expected_goals(home, away)
            league_ctx = LeagueContext(
                home_goals=euro_model.book.mu * euro_model.book.home_adv,
                away_goals=euro_model.book.mu)
        elif book is not None and book.teams:
            h_key = teams.best_match(home, book.teams)
            a_key = teams.best_match(away, book.teams)
            prior_known = {"home": h_key is not None, "away": a_key is not None}
            prior = book.expected_goals(h_key or home, a_key or away)
            league_ctx = LeagueContext(home_goals=book.mu * book.home_adv,
                                       away_goals=book.mu)
            xgb = self.xg_book(lg.code)
            if xgb is not None and xgb.teams:
                hx = teams.best_match(home, xgb.teams)
                ax = teams.best_match(away, xgb.teams)
                if hx and ax:
                    px = xgb.expected_goals(hx, ax)
                    prior = mm.blend_lambdas(prior, px, XG_WEIGHT)
                    xg_used = True
            for side, ok in prior_known.items():
                if not ok:
                    notes.append(f"{home if side == 'home' else away}: нет в истории "
                                 "лиги — в рейтинге взята средняя сила.")
        elif lg.csv:
            notes.append("История лиги не загрузилась — прогноз только по форме.")
        else:
            notes.append("Еврокубок без межлигового рейтинга — прогноз по форме "
                         "во внутренней лиге (сильно переоценивает слабые лиги).")

        # травмы/дисквалификации (АПЛ, FPL): список + скромная поправка к атаке
        # в модельной части; линия их уже учла, итог на 90% от неё
        # подтверждённые составы (за ~час до матча): кто из основы не в старте
        lineups, lu = self._lineups(home, away, kickoff), None
        if lineups and lineups.get("confirmed"):
            lu = lineups.pop("_sides")
            if prior is not None:
                prior = (prior[0] * lu["home"].attack_multiplier(),
                         prior[1] * lu["away"].attack_multiplier())

        absences = {}
        if lg.code == "PL":
            try:
                inj = self.injuries()
                for side, name in (("home", home), ("away", away)):
                    absences[side] = inj.absences(name)
                # состав известен — он точнее статусов травм, второй раз не режем
                if prior is not None and lu is None:
                    prior = (prior[0] * inj.attack_multiplier(home),
                             prior[1] * inj.attack_multiplier(away))
            except Exception as e:
                notes.append(f"Травмы недоступны ({type(e).__name__}).")

        # Форма из API — только запасной вариант: football-data отдаёт ВСЕ
        # матчи команды (кубки со слабыми соперниками), из-за чего тоталы
        # завышаются, а рейтинг по истории на бэктесте точнее и откалиброван.
        hf = af = None
        if prior is None:
            hf = self._form(home_id if home_id is not None else home, lg.code)
            af = self._form(away_id if away_id is not None else away, lg.code)
            if hf is None and af is None:
                raise RuntimeError("Нет данных ни по рейтингу, ни по форме")

        from .tune import params as league_params
        ctx = MatchContext(use_xg=False, rho=league_params(lg.code)[2])
        if prior is not None:
            ctx.prior_weight = 1.0
        hf = hf or TeamForm(home, [])
        af = af or TeamForm(away, [])
        hf.name, af.name = home, away

        line = lookup_odds(self.odds_map(lg.code), home, away) if with_odds else None
        odds = (line or {}).get("best") or None
        fair = (line or {}).get("fair") or {}
        pin = ((line or {}).get("per_book") or {}).get("pinnacle") or {}

        # чистая модель — второе мнение
        model_rep = analyze(hf, af, league_ctx, ctx, None, prior=prior)
        p1x2, overs = mm.market_probs(fair, pin)
        if p1x2 and not overs:
            # у «честной» конторы нет тотала — берём из лучших цен (это
            # только форма кривой, маржу снимаем)
            _, overs = mm.market_probs(odds or {})
        if p1x2:
            # итог от рынка: λ, зашитые в честную линию, + немного модели
            lam_mkt = mm.implied_lambdas(p1x2, overs, rho=ctx.rho)
            # вес рынка = 1 − адаптивный вес модели (сид football 0.1 → 0.9,
            # как прежний MARKET_WEIGHT; учится по rolling CLV)
            from . import calibration
            final = mm.blend_lambdas((model_rep.lam_home, model_rep.lam_away),
                                     lam_mkt,
                                     weight=1 - calibration.get_blend("football"))
            fctx = MatchContext(use_xg=False, rho=ctx.rho, prior_weight=1.0)
            rep = analyze(hf, af, league_ctx, fctx, None, prior=final)
            # расхождения цен — против ЧИСТОЙ линии по тому же исходу (так
            # проверено на истории: Pinnacle vs лучший кэф ≈ 0 ROI)
            rep.value_bets = mm.price_edges(fair, odds, sharp=pin) if odds else []
        else:
            rep = analyze(hf, af, league_ctx, ctx, odds, prior=prior)

        d = report.report_to_dict(rep)
        d["model_1x2"] = {k: round(v, 4) for k, v in model_rep.one_x_two.items()}
        d["model_over25"] = round(model_rep.totals[2.5]["over"], 4)
        d["model_btts"] = round(model_rep.btts["yes"], 4)
        bt = {}
        if (with_btts or with_props) and line and line.get("event_id"):
            bt = self.btts_odds(line.get("sport", ""), line["event_id"], props=with_props)
            if bt.get("btts") or (bt.get("best") or {}).get("btts"):
                d["btts_odds"] = bt
                fb = (bt.get("fair") or {}).get("btts") or {}
                if fb.get("yes") and fb.get("no"):
                    from .value import remove_margin, remove_margin_shin
                    pb = ((bt.get("per_book") or {}).get("pinnacle") or {}).get("btts") or {}
                    if pb.get("yes") and pb.get("no"):
                        pf = remove_margin_shin({"yes": pb["yes"], "no": pb["no"]})
                    else:
                        pf = remove_margin({"yes": fb["yes"], "no": fb["no"]})
                    d["btts"] = {"yes": round(pf["yes"], 4), "no": round(pf["no"], 4)}
        if with_props:
            d["props"] = self._props(d, lg.code, home, away, bt)
        d["model_lambda"] = {"home": round(model_rep.lam_home, 3),
                             "away": round(model_rep.lam_away, 3)}
        d["basis"] = "market" if p1x2 else "model"
        d.update({
            "competition": lg.code, "competition_name": lg.name,
            "kickoff": kickoff,
            "sources": {
                "form": bool(hf.matches) and bool(af.matches),
                "form_games": [len(hf.matches), len(af.matches)],
                "ratings": prior is not None,
                "ratings_known": prior_known,
                "xg": xg_used,
                "odds": bool(odds),
                "books": (line or {}).get("books", 0),
            },
            "odds": odds or {},
            "fair_odds": fair,
            "avg_odds": (line or {}).get("avg") or {},
            "book_odds": (line or {}).get("per_book") or {},
            "absences": {side: [{"name": a.name, "position": a.position,
                                 "p_out": round(a.p_out, 2), "news": a.news,
                                 "xgi_share": round(a.xgi_share, 3)}
                                for a in lst] for side, lst in absences.items()},
            "notes": notes,
            "lineups": lineups or {},
        })
        if p1x2:
            d["market_1x2"] = {k: round(v, 4) for k, v in p1x2.items()}
        elo = self._elo_1x2(lg.code, home, away, rep.lam_home + rep.lam_away,
                            euro_model)
        if elo:
            d["elo_1x2"] = elo
        _finalize_1x2(d, p1x2, overs if p1x2 else {}, elo)
        d["team_totals"] = _team_totals(d)
        try:   # форма по чемпионату (локальные CSV, бесплатно)
            from .form import team_form
            d["recent_form"] = {s: team_form(n, directory=self.hist_dir)
                                for s, n in (("home", home), ("away", away))}
        except Exception:
            d["recent_form"] = {}
        if with_odds and self.ru_books is not None:
            try:   # Пари/Фонбет — бесплатно, без кредитов
                d["ru_odds"] = self.ru_books.prices(home, away, kickoff, lg.code)
                d["ru_open"] = self._ru_snapshot(home, away, kickoff, d["ru_odds"])
            except Exception as e:
                notes.append(f"Линии Пари/Фонбета недоступны ({type(e).__name__}).")
        d["verdict"] = _verdict(d)
        self.cache.put(key, d)
        if with_odds and d.get("basis") == "market":
            try:   # бумажная ставка footy по каждому разобранному матчу (без кредитов)
                from . import paper
                paper.record_football(d)
            except Exception as e:
                print(f"paper: {e}")
            try:   # виртуальный банк 5 000 → 100 000: ставки на выбор бота
                from . import vbank
                vbank.record_football(d)
            except Exception as e:
                print(f"vbank: {e}")
        return d

    def express(self, competitions: Sequence[str], hours: float = 48.0,
                market_only: bool = True, **kw):
        """Экспрессы с макс. шансом захода по матчам ближайших `hours` часов.

        market_only — только матчи с линией (итог от рынка точнее модели).
        Возвращает (варианты, надёжных исходов, матчей просмотрено).
        """
        from . import express as ex
        now = datetime.now(timezone.utc)
        analyses = []
        for comp in competitions:
            try:
                fixtures = self.upcoming(comp, days=max(1, int(hours // 24) + 1))
            except Exception:
                continue
            for f in fixtures:
                try:
                    ko = datetime.fromisoformat(f.utc.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if not now < ko <= now + timedelta(hours=hours):
                    continue
                try:
                    d = self.analyze_fixture(f)
                except Exception:
                    continue
                if market_only and d.get("basis") != "market":
                    continue
                analyses.append(d)
        target = kw.pop("target", None)
        if target:
            variants = ex.build_target(analyses, float(target))
            considered = len(analyses)
        else:
            variants, considered = ex.build(analyses, **kw)
        return variants, considered, len(analyses)

    def analyze_fixture(self, fx: Fixture, with_odds: bool = True,
                        with_btts: bool = False, with_props: bool = False) -> dict:
        d = self.analyze(fx.competition, fx.home, fx.away, home_id=fx.home_id,
                         away_id=fx.away_id, kickoff=fx.utc, with_odds=with_odds,
                         with_btts=with_btts, with_props=with_props)
        d["fixture_id"] = fx.id
        if with_odds and d.get("basis") == "market":
            try:   # снимок в журнал при любом разборе (не чаще раза в час) — бесплатно
                from . import journal
                journal.snapshot_once(d, fx)
            except Exception as e:
                print(f"journal: {e}")
        return d


# вес Elo в итоге без линии: walk-forward 2024–2026, 8 лиг, 4380 матчей —
# модель 0.9933, Elo 0.9896, модель+Elo 50/50 0.9878 (log-loss 1X2). К линии
# ни модель, ни Elo не добавляют точности (0.9679 -> 0.9682+), поэтому при
# наличии линии итог по 1X2 — чистая линия.
ELO_WEIGHT_NO_LINE = 0.5


def _pool(a: dict, b: dict, w: float) -> dict:
    import math
    q = {k: (a[k] ** (1 - w)) * (b[k] ** w) for k in ("home", "draw", "away")}
    z = sum(q.values())
    return {k: v / z for k, v in q.items()}


def _team_totals(d: dict) -> dict:
    """Индивидуальные тоталы: P(команда забьёт > 0.5 / > 1.5) из матрицы счёта,
    подогнанной под 1X2, ТБ 2.5 и «обе забьют» (coupon.fitted_matrix).

    Голый Пуассон по λ без учёта линии ОЗ завышал «аутсайдер забьёт» на 3–6
    п.п. (21.10: Lincoln — Twente 57% по Пуассону против 51% по матрице) —
    отсюда были ложные ✅ на ИТБ аутсайдеров."""
    from .coupon import fitted_matrix
    m = fitted_matrix(d)
    n = len(m)
    out = {}
    for side in ("home", "away"):
        def goals(k, s=side):
            return sum(m[i][j] for i in range(n) for j in range(n)
                       if (i if s == "home" else j) >= k)
        out[side] = {"0.5": round(goals(1), 4), "1.5": round(goals(2), 4)}
    return out


def _finalize_1x2(d: dict, p1x2: Optional[dict], overs: dict, elo: Optional[dict]) -> None:
    """Итоговые 1X2/двойной шанс/тоталы: линия, если есть; иначе модель+Elo."""
    if p1x2:
        fin = dict(p1x2)
        for ln, p in overs.items():
            key = f"{ln:g}"
            if key in d["totals"]:
                d["totals"][key] = {"over": round(p, 4), "under": round(1 - p, 4)}
    elif elo:
        fin = _pool(d["1x2"], elo, ELO_WEIGHT_NO_LINE)
        d["basis"] = "model+elo"
    else:
        return
    d["1x2"] = {k: round(v, 4) for k, v in fin.items()}
    d["double_chance"] = {"1X": round(fin["home"] + fin["draw"], 4),
                          "12": round(fin["home"] + fin["away"], 4),
                          "X2": round(fin["draw"] + fin["away"], 4)}


def _verdict(d: dict) -> str:
    """Короткий честный итог по матчу."""
    p = d["1x2"]
    fav = max(p, key=p.get)
    name = {"home": ru(d["home"]), "draw": "ничья", "away": ru(d["away"])}[fav]
    conf = p[fav]
    level = "уверенный" if conf >= 0.6 else ("умеренный" if conf >= 0.45 else "слабый")
    basis = "по линии и модели" if d.get("basis") == "market" else "по модели"
    parts = [f"Фаворит ({basis}): {name} ({conf * 100:.0f}%, {level})."]
    tot = d["totals"].get("2.5", {})
    if tot:
        side = "больше" if tot.get("over", 0) >= 0.5 else "меньше"
        parts.append(f"Тотал 2.5: скорее {side} "
                     f"({max(tot.get('over', 0), tot.get('under', 0)) * 100:.0f}%).")
    if d.get("basis") == "market":
        m, k = d.get("model_1x2", {}), d.get("market_1x2", {})
        gap = max(abs(m.get(x, 0) - k.get(x, 0)) for x in ("home", "draw", "away"))
        if gap >= 0.08:
            parts.append(f"Модель расходится с линией на {gap * 100:.0f} п.п. — "
                         "обычно права линия (составы, травмы), проверь новости.")
        vb = [b for b in d["value_bets"] if b["ev"] > 0.02]
        if vb:
            b = vb[0]
            parts.append(f"Лучший кэф выше честной линии: {_bet_label(b)} @ "
                         f"{b['book_odds']:.2f} (EV {b['ev'] * 100:+.1f}%). На "
                         "истории такие ставки дают около нуля — не источник дохода.")
    else:
        parts.append("Линии нет — прогноз по модели и Elo (вместе точнее, чем "
                     "по отдельности, но букмекерам на истории уступают).")
    return " ".join(parts)


# ------------------------------------------------------------ текст для бота
def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


PROP_NAMES = {"corners": "угл.", "cards": "карт."}
# доверие к мнению модели против линии (walk-forward): по угловым модель не лучше
# среднего лиги, по карточкам — чуть лучше; голы/исход — модель + Elo
SKILL = {"corners": 0.3, "cards": 0.6}
# «явно занижен»: лучший кэф ниже честного больше чем на 2%
CHEAP = 0.98


def market_rows(d: dict) -> List[dict]:
    """Все рынки матча: шанс (линия, иначе модель), модель, Elo, лучший кэф."""
    from . import style as st
    from .data.rubk import price_for
    rows = []

    def add(group, label, prob, model=None, best=None, book=None, elo=None, side=None):
        if prob is not None and 0 < prob < 1:
            ru, ru_open = {}, {}
            for bk, o in (d.get("ru_odds") or {}).items():
                x = price_for(o, group, label, side)
                if x:
                    ru[bk] = x
            for bk, o in (d.get("ru_open") or {}).items():
                x = price_for(o, group, label, side)
                if x:
                    ru_open[bk] = x
            rows.append({"group": group, "label": label, "prob": prob, "model": model,
                         "best": best, "book": book, "elo": elo, "side": side, "ru": ru,
                         "ru_open": ru_open})

    from .express import _dutch
    p1, m1, e1 = d["1x2"], d.get("model_1x2") or {}, d.get("elo_1x2") or {}
    bx = (d.get("odds") or {}).get("1x2") or {}
    names = {"home": f"П1 {ru(d['home'])}", "draw": "Ничья", "away": f"П2 {ru(d['away'])}"}
    for k in ("home", "draw", "away"):
        add("1x2", names[k], p1[k], m1.get(k), bx.get(k), elo=e1.get(k))
    for lbl, ks in (("1X", ("home", "draw")), ("X2", ("draw", "away")), ("12", ("home", "away"))):
        add("dc", lbl, sum(p1[k] for k in ks), sum(m1[k] for k in ks) if m1 else None,
            _dutch(*(bx.get(k) for k in ks)), elo=sum(e1[k] for k in ks) if e1 else None)

    t, bo = d["totals"], (d.get("odds") or {}).get("totals") or {}
    for ln in ("1.5", "2.5", "3.5", "4.5"):   # ТМ 4.5 часто вероятнее ТБ 1.5 — сравниваем оба
        if ln not in t:
            continue
        b = bo.get(ln) or {}
        mo = d.get("model_over25") if ln == "2.5" else None
        add("goals", f"ТБ {ln}", t[ln]["over"], mo, b.get("over"))
        add("goals", f"ТМ {ln}", t[ln]["under"], None if mo is None else 1 - mo, b.get("under"))
    bb = ((d.get("btts_odds") or {}).get("best") or {}).get("btts") or {}
    mb = d.get("model_btts")
    add("btts", "Обе забьют — да", d["btts"]["yes"], mb, bb.get("yes"))
    add("btts", "Обе забьют — нет", 1 - d["btts"]["yes"], None if mb is None else 1 - mb, bb.get("no"))
    from . import style as st
    for side in ("home", "away"):
        tt = (d.get("team_totals") or {}).get(side) or {}
        for ln in ("0.5", "1.5"):
            add("team", f"ИТБ {ln} {ru(d[side])}", tt.get(ln), side=side)
    for kind, pr in (d.get("props") or {}).items():
        line, model = _half(pr.get("line")), _half((pr.get("model") or {}).get("over"))
        src = line or model
        main = pr.get("main") if pr.get("main") in src else (min(src, key=lambda x: abs(src[x] - 0.5)) if src else None)
        if not main:
            continue
        lines = sorted(src, key=float)
        i = lines.index(main)
        for ln in lines[max(0, i - 1):i + 2]:
            p = src[ln]
            m = model.get(ln) if line else None
            b = (pr.get("best") or {}).get(ln) or {}
            add(kind, f"ТБ {ln} {PROP_NAMES[kind]}", p, m, b.get("over"))
            add(kind, f"ТМ {ln} {PROP_NAMES[kind]}", 1 - p, None if m is None else 1 - m,
                b.get("under"))
    return rows


def _half(lines: Optional[dict]) -> dict:
    """Только линии x.5: на целых возможен возврат, «брать не ниже» там другое."""
    return {k: v for k, v in (lines or {}).items() if float(k) % 1 == 0.5}


def _agrees(r: dict) -> bool:
    from .alerts import ELO_SLACK, MODEL_SLACK
    ok_m = r["model"] is None or r["model"] >= r["prob"] - MODEL_SLACK
    ok_e = r.get("elo") is None or r["elo"] >= r["prob"] - ELO_SLACK
    return ok_m and ok_e


def market_verdict(d: dict) -> List[str]:
    """✅ советую (цена выше честной) / 🔎 сверь в своей конторе / ❌ не брать."""
    from . import style as st
    from .alerts import MIN_EV, MIN_PROB
    from .value import min_price
    rows = market_rows(d)
    good = [r for r in rows if r["best"] and r["prob"] >= MIN_PROB and _agrees(r)
            and r["prob"] * r["best"] - 1 >= MIN_EV]
    good.sort(key=lambda r: -(r["prob"] * r["best"]))
    out = []
    for r in good[:3]:
        out.append(f"✅ <b>СОВЕТУЮ: {_esc(r['label'])} @ {r['best']:.2f}</b>")
        out.append(f"      шанс {_pct(r['prob'])}"
                   + (f" (модель {_pct(r['model'])})" if r["model"] is not None else "")
                   + f" · брать не ниже {min_price(r['prob']):.2f}")
    if not good:
        out.append("❌ <b>По ценам в нашей базе перевеса нет</b> — смотри кэфы своей конторы ниже")
    shown = {r["label"] for r in good[:3]}

    def cheap(r):   # лучший кэф в базе явно ниже честного — уже знаем, что не брать
        return r["best"] is not None and r["best"] < CHEAP / r["prob"] \
            and r["group"] not in ("corners", "cards")

    def lean(r):    # насколько модель (и Elo) выше линии, с поправкой на точность модели
        xs = [x for x in (r["model"], r.get("elo")) if x is not None]
        return (sum(xs) / len(xs) - r["prob"]) * SKILL.get(r["group"], 1.0)

    cands = [r for r in rows if r["label"] not in shown and r["model"] is not None
             and 0.4 <= r["prob"] <= 0.85 and _agrees(r) and not cheap(r)]
    cands.sort(key=lambda r: (-lean(r), -r["prob"]))
    picked, per = [], {}
    for r in cands:   # не больше одного исхода с рынка угловых/карточек
        if r["group"] in ("corners", "cards") and per.get(r["group"]):
            continue
        per[r["group"]] = 1
        picked.append(r)
    cands = picked
    if cands:
        out += ["", "🔎 <b>Сверь в своей конторе</b> <i>(линия и модель согласны; "
                    "кэф не ниже — ✅ бери)</i>"]
        for r in cands[:4]:
            elo = f", Elo {_pct(r['elo'])}" if r.get("elo") is not None else ""
            seen = f" <i>(лучший у нас {r['best']:.2f})</i>" \
                if r["best"] and r["group"] not in ("corners", "cards") else ""
            out.append(f"• {_esc(r['label'])} — {_pct(r['prob'])} "
                       f"(модель {_pct(r['model'])}{elo}) → от <b>{min_price(r['prob']):.2f}</b>{seen}")
    # угловые/карточки: единственная цена — сам Pinnacle, она всегда «ниже честной»
    bad = [r for r in rows if 0.55 <= r["prob"] <= 0.9 and cheap(r) and r["label"] not in shown]
    if bad:
        r = max(bad, key=lambda r: r["prob"])
        out.append(f"❌ Не брать: {_esc(r['label'])} @ {r['best']:.2f} — шанс {_pct(r['prob'])}, "
                   f"кэф занижен (честно от {min_price(r['prob']):.2f})")
    return out


def format_text(d: dict) -> str:
    """Разбор матча для Telegram (parse_mode=HTML): все рынки — исход, двойной
    шанс, голы, ОЗ, инд. тоталы, угловые, карточки; советуем самые выгодные."""
    from . import style as st
    p, t = d["1x2"], d["totals"]
    h, a = ru(d["home"]), ru(d["away"])
    lines = [f"⚽ <b>{_esc(h)} — {_esc(a)}</b>"]
    if d.get("kickoff"):
        lines.append(f"{st.flag(d.get('competition', ''))} {_esc(d.get('competition_name', ''))}"
                     f" · 🕒 {st.msk(d['kickoff'])} МСК")
    lines += ["", f"📊 <b>Исход</b>: П1 <b>{_pct(p['home'])}</b> · X <b>{_pct(p['draw'])}</b> · "
                  f"П2 <b>{_pct(p['away'])}</b>"]
    src = []
    known = (d.get("sources") or {}).get("ratings_known") or {}
    if d.get("basis") == "market" and d.get("model_1x2") and \
            (not known or (known.get("home") and known.get("away"))):
        m = d["model_1x2"]
        src.append(f"модель {m['home'] * 100:.0f}·{m['draw'] * 100:.0f}·{m['away'] * 100:.0f}")
    if d.get("elo_1x2"):
        e = d["elo_1x2"]
        src.append(f"Elo {e['home'] * 100:.0f}·{e['draw'] * 100:.0f}·{e['away'] * 100:.0f}")
    if src:
        lines.append(f"<i>{' · '.join(src)}</i>")
    lines += [f"🥅 <b>Голы</b> ≈ {d['lambda']['home']:.1f} : {d['lambda']['away']:.1f}",
              f"ТБ1.5 {_pct(t['1.5']['over'])} · ТБ2.5 {_pct(t['2.5']['over'])} · "
              f"ТБ3.5 {_pct(t['3.5']['over'])} · ОЗ да {_pct(d['btts']['yes'])}"]
    for side, name in (("home", h), ("away", a)):
        f = (d.get("recent_form") or {}).get(side)
        if f:
            last = ", ".join(f"{x['gf']}:{x['ga']} {'д' if x['home'] else 'г'} {ru(x['opp'])}"
                             for x in f["last"][:5])
            lines.append(f"📈 {_esc(name)}: <b>{f['marks']}</b> · голы {f['gf10']:.1f}:{f['ga10']:.1f} "
                         f"за {f['n10']} · <i>{_esc(last)}</i>")
    tt = d.get("team_totals") or {}
    if tt:
        lines.append(f"Забьёт: {_esc(h)} {_pct(tt['home']['0.5'])} (2+ {_pct(tt['home']['1.5'])}) · "
                     f"{_esc(a)} {_pct(tt['away']['0.5'])} (2+ {_pct(tt['away']['1.5'])})")
    for kind, icon, name in (("corners", "🚩", "Угловые"), ("cards", "🟨", "Карточки")):
        pr = (d.get("props") or {}).get(kind)
        if not pr:
            continue
        m, line, main = pr.get("model"), pr.get("line") or {}, pr.get("main")
        head = f"{icon} <b>{name}</b>"
        if m:
            head += f" ≈ {m['home'] + m['away']:.1f} ({m['home']:.1f} : {m['away']:.1f})"
        lines += ["", head]
        if main:
            mo = (m or {}).get("over", {}).get(main)
            lines.append(f"линия {main}: ТБ {_pct(line[main])} · ТМ {_pct(1 - line[main])}"
                         + (f" <i>(модель ТБ {_pct(mo)})</i>" if mo is not None else ""))
        elif m:
            ln = min(m["over"], key=lambda x: abs(m["over"][x] - 0.5))
            lines.append(f"линии нет — по модели: {ln}: ТБ {_pct(m['over'][ln])}")
    if d.get("props"):
        lines.append("<i>угловые/карточки: если в конторе нет отдельного тотала — "
                     "см. 🧩 «победа + тотал» внизу; красная = 1 или 2 — сверь правила</i>")
    lines.append("🎯 Счёт: " + " · ".join(f"{sc} ({_pct(pr)})" for sc, pr in d["correct_scores"][:3]))
    extra = []
    for side in ("home", "away"):
        lst = (d.get("absences") or {}).get(side) or []
        if lst:
            parts = []
            for x in lst[:4]:
                tag = "" if x["p_out"] >= 0.99 else f" {(1 - x['p_out']) * 100:.0f}%"
                parts.append(f"{x['name']}{tag}")
            extra.append(f"🚑 {_esc(ru(d[side]))}: {_esc(', '.join(parts))}")
    extra += lineup_lines(d)
    if extra:
        lines += [""] + extra
    lines += ["", st.DIV] + market_verdict(d) + [st.DIV]
    lines += min_price_lines(d)
    lines += ru_lines(d)
    lines += combo_lines(d)
    for n in d.get("notes", []):
        lines.append(f"<i>⚠️ {_esc(n)}</i>")
    return "\n".join(lines)


# P(больше | исход) / P(больше) — 9306 матчей 8 лиг 2023–2026 (CSV football-data):
# при ничьей карточек больше, у победившей команды — меньше; угловые почти не зависят
COMBO_ADJ = {"corners": {"home": 0.98, "away": 1.01},
             "cards": {"home": 0.95, "away": 1.0},
             "own_cards": 0.93,      # у победителя (сам «соперник» проигравшего)
             "opp_cards": 1.04}      # у проигравшего соперника


def _p_team_over(mu: float, line: float = 1.5) -> float:
    import math
    k = int(line)
    return 1 - sum(math.exp(-mu) * mu ** i / math.factorial(i) for i in range(k + 1))


def combo_lines(d: dict) -> List[str]:
    """«Победа + тотал угловых/карточек» — пороги для контор, где отдельного
    тотала нет (как «Исход и статистика» в Пари Матче)."""
    from . import style as st
    from .value import min_price as mp
    pr = d.get("props") or {}
    if not pr:
        return []
    mains = {}
    for kind in ("cards", "corners"):
        x = pr.get(kind) or {}
        src = _half(x.get("line")) or _half((x.get("model") or {}).get("over"))
        if src:
            main = x.get("main") if x.get("main") in src else min(src, key=lambda k: abs(src[k] - 0.5))
            mains[kind] = (main, src[main])
    if not mains:
        return []
    cm = (pr.get("cards") or {}).get("model") or {}
    out = ["", "🧩 <b>Победа + тотал</b> <i>(если отдельного тотала нет; брать не ниже)</i>"]
    for side, opp in (("home", "away"), ("away", "home")):
        pw = d["1x2"][side]
        parts = []
        if "cards" in mains:
            ln, po = mains["cards"]
            po = min(0.99, po * COMBO_ADJ["cards"][side])
            parts.append(f"   ж/к &lt;{ln} — {mp(pw * (1 - po)):.2f} · &gt;{ln} — {mp(pw * po):.2f}")
        if cm.get(opp) is not None:
            po = min(0.99, _p_team_over(cm[opp]) * COMBO_ADJ["opp_cards"])
            parts.append(f"   ж/к у соперника &lt;1.5 — {mp(pw * (1 - po)):.2f} · &gt;1.5 — {mp(pw * po):.2f}")
        if "corners" in mains:
            ln, po = mains["corners"]
            po = min(0.99, po * COMBO_ADJ["corners"][side])
            parts.append(f"   угловых &lt;{ln} — {mp(pw * (1 - po)):.2f} · &gt;{ln} — {mp(pw * po):.2f}")
        out.append(f"<b>{_esc(ru(d[side]))}</b> победит ({_pct(pw)}) и:")
        out += parts
    return out


def ru_groups(rows: List[dict]) -> List[List[str]]:
    """Конторы с одинаковой линией — в одну колонку (Пари и Фонбет совпадают)."""
    books = sorted({b for r in rows for b in r["ru"]}, key=lambda b: ("pari", "fonbet").index(b)
                   if b in ("pari", "fonbet") else 9)
    groups: List[List[str]] = []
    for b in books:
        for g in groups:
            both = [r for r in rows if b in r["ru"] and g[0] in r["ru"]]
            if both and all(r["ru"][b] == r["ru"][g[0]] for r in both):
                g.append(b)
                break
        else:
            groups.append([b])
    return groups


def ru_lines(d: dict) -> List[str]:
    """Пари/Фонбет/Марафон: их кэф против порога «брать от» по всем рынкам."""
    from .cards import RU_NAMES, bet_name
    from .value import min_price as mp
    rows = [r for r in market_rows(d) if r.get("ru") and 0.3 <= r["prob"] <= 0.93]
    if not rows:
        return []
    groups = ru_groups(rows)
    gname = ["/".join(RU_NAMES.get(b, b) for b in g) for g in groups]
    out = ["", "🇷🇺 <b>Российские конторы сейчас</b> <i>(✅ — кэф не ниже порога «брать от»)</i>"]
    from .cards import USER_BOOKS, _ru_best
    # сначала то, что есть в Пари/Фонбете (там ставишь); ✅ — только по их кэфу
    rows.sort(key=lambda r: (_ru_best(r) is None, -(_ru_best(r) or (0, max(r["ru"].values())))[1]
                             * r["prob"]))
    for r in rows[:12]:
        need = mp(r["prob"])
        mine = _ru_best(r)
        got = [(n, g, next((r["ru"][b] for b in g if b in r["ru"]), None))
               for g, n in zip(groups, gname)]
        got = [(n, g, x) for n, g, x in got if x]
        parts = [f"<b>{n} {x:.2f}</b>" if mine and x == mine[1] and g[0] in USER_BOOKS
                 else f"{n} {x:.2f}" + ("" if g[0] in USER_BOOKS else " (для сравнения)")
                 for n, g, x in got]
        if mine is None:
            parts.append("в Пари такой линии нет")
        mark = "✅" if mine and mine[1] >= need else "❌"
        out.append(f"{mark} {_esc(bet_name(r['label'], r.get('side')))}: " + " · ".join(parts)
                   + f" <i>(нужно {need:.2f}, шанс {_pct(r['prob'])})</i>")
    return out


def min_price_lines(d: dict) -> List[str]:
    """«Брать не ниже»: кэф, ниже которого ставка в минус (сверка с любой конторой)."""
    from . import style as st
    from .value import min_price as mp
    t = d["totals"]
    out = ["💰 <b>Брать не ниже</b> <i>(сверяй с любой конторой)</i>"]
    out.append("Голы: " + " · ".join(
        f"ТБ{ln} {mp(t[ln]['over']):.2f} / ТМ {mp(t[ln]['under']):.2f}"
        for ln in ("1.5", "2.5", "3.5") if ln in t))
    bt = d.get("btts") or {}
    if bt.get("yes"):
        out.append(f"Обе забьют: да {mp(bt['yes']):.2f} · нет {mp(1 - bt['yes']):.2f}")
    tt = d.get("team_totals") or {}
    if tt:
        out.append("ИТБ0.5: " + " · ".join(
            f"{_esc(ru(d[s]))} {mp(tt[s]['0.5']):.2f}" for s in ("home", "away")))
        out.append("ИТБ1.5: " + " · ".join(
            f"{_esc(ru(d[s]))} {mp(tt[s]['1.5']):.2f}" for s in ("home", "away")))
    for kind, name in (("corners", "Угловые"), ("cards", "Карточки")):
        pr = (d.get("props") or {}).get(kind) or {}
        src = _half(pr.get("line")) or _half((pr.get("model") or {}).get("over"))
        if not src:
            continue
        main = pr.get("main") if pr.get("main") in src else min(src, key=lambda x: abs(src[x] - 0.5))
        ls = sorted(src, key=float)
        i = ls.index(main)
        out.append(f"{name}: " + " · ".join(
            f"{ln}: ТБ {mp(src[ln]):.2f} / ТМ {mp(1 - src[ln]):.2f}" for ln in ls[max(0, i - 1):i + 2]))
    p, dc = d["1x2"], d.get("double_chance") or {}
    out.insert(1, f"Исход: П1 {mp(p['home']):.2f} · X {mp(p['draw']):.2f} · П2 {mp(p['away']):.2f}"
               + (f" · 1X {mp(dc['1X']):.2f} · X2 {mp(dc['X2']):.2f} · 12 {mp(dc['12']):.2f}"
                  if dc else ""))
    return out


def lineup_lines(d: dict) -> List[str]:
    """Подтверждённые составы и кто из основы не в старте."""
    from . import style as st
    lu = d.get("lineups") or {}
    if lu.get("pending"):
        return ["📋 Составы ещё не объявлены (обычно за ~час до матча)."]
    if not lu.get("confirmed"):
        return []
    src = sorted({x for side in ("home", "away") for x in (lu.get(side) or {}).get("sources") or []},
                 key=lambda x: x.startswith("основа"))
    out = ["📋 <b>Составы подтверждены</b>" + (f" <i>({_esc(', '.join(src))})</i>" if src else "")]
    for side in ("home", "away"):
        for n in (lu.get(side) or {}).get("notes") or []:
            out.append(f"⚠️ {_esc(ru(d[side]))}: {_esc(n)}")
    for side in ("home", "away"):
        s = lu.get(side) or {}
        miss = s.get("missing") or []
        if miss:
            names = ", ".join(f"{m['name']}" + (f" ({m['share'] * 100:.0f}% атаки)"
                                                 if m.get("share", 0) >= 0.1 else "")
                              for m in miss[:5])
            tag = " — <b>ротация</b>" if s.get("rotation") else ""
            out.append(f"🔄 {_esc(ru(d[side]))}: нет в старте {_esc(names)}{tag}")
        elif s.get("known"):
            out.append(f"👌 {_esc(ru(d[side]))}: основа на месте")
    return out


def _bet_label(b: dict) -> str:
    """«Больше» -> «ТБ 2.5», остальное как есть."""
    m, sel = b.get("market", ""), b.get("selection", "")
    if m.startswith("Тотал"):
        line = m.split()[-1]
        return f"{'ТБ' if sel == 'Больше' else 'ТМ'} {line}"
    return sel


def _fmt_kickoff(utc: str) -> str:
    try:
        dt = datetime.fromisoformat(utc.replace("Z", "+00:00"))
    except ValueError:
        return utc
    return dt.astimezone(timezone.utc).strftime("%d.%m %H:%M UTC")


def fixture_dict(f: Fixture) -> dict:
    return asdict(f)
