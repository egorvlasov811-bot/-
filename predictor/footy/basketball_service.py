"""NBA для бота: ближайшие матчи, модель с поправкой на состав, линия, разбор.

Честно о точности (README, walk-forward): модель с составами (log-loss
0.593) намного лучше Elo, но уступает закрывающей линии (0.576), а ставки
против линии на истории в минусе. Поэтому итог — честная линия (Pinnacle или
среднее без маржи), модель — только второе мнение, как в NHL. Ставка — если
лучший кэф выше честного (EV ≥ +1%), шанс ≥ 35% и модель не против
(≥ линия − 3 п.п.).

Состав: травмы ESPN (Out / Doubtful / Day-To-Day) и текущий ростер команды
(учитывает обмены) -> сдвиг Availability. Дополнительно (ТЗ): игрок со usage
proxy >25% точно out -> тотал команды минус его средние очки+передачи.
Отдых (ТЗ): b2b фиксирован в модели (тотал −3, фора −1.5); отдых 3+ дней
против вчерашней игры соперника -> +2 очка отдохнувшей команде.
Линия: The Odds API basketball_nba, рынки h2h + spreads + totals — 3 кредита
за запрос, кэш 30 минут, по запросу.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from . import basketball as bb
from . import teams as tm
from .data.nba import NbaData, NbaGame, _get
from .hockey_service import HBet, _esc, _pct
from .value import remove_margin, remove_margin_shin

MSK = timezone(timedelta(hours=3))
SPORT_KEY = "basketball_nba"
MIN_EV, MIN_PROB, MODEL_SLACK, DISAGREE = 0.01, 0.35, 0.03, 0.08
# неосновные линии фор/тоталов (|цена дальше ~±10 очков) — показываем в карточке
# для сверки с Пари, но совет (✅/🟡) по-прежнему требует MIN_PROB / PLAYABLE_PROB
LINE_MIN, LINE_MAX = 0.15, 0.85
# сила поправки на состав (подобрано на 2024/25, проверено на 2025/26)
BETA, GAMMA = 0.153, 0.124
# вероятность выхода по статусу травмы ESPN
PLAY_PROB = {"out": 0.0, "doubtful": 0.25, "questionable": 0.5, "day-to-day": 0.6,
             "probable": 0.9}
KEY_PLAYER = 12.0   # Game Score, с которого игрок «ключевой» для предупреждений


@dataclass
class Absence:
    name: str
    status: str
    value: float
    play: float
    pid: str = ""        # для поправки «звезда out»: usage и очки+ассисты из boxscore


@dataclass
class BView:
    game: NbaGame
    model: dict
    line: dict = field(default_factory=dict)
    bets: List[HBet] = field(default_factory=list)
    picks: List[tuple] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    likely: Optional[HBet] = None
    absent: Tuple[list, list] = ((), ())
    b2b: Tuple[bool, bool] = (False, False)
    rest_adv: Optional[str] = None        # фактор «отдых 3+ дней против вчерашней игры»
    star_out: Tuple[float, float] = (0.0, 0.0)   # минус тоталу за звёзд out (х, г)
    dense: Tuple[bool, bool] = (False, False)    # плотный календарь (х, г)


def _play(status: str) -> float:
    s = (status or "").lower()
    for k, v in PLAY_PROB.items():
        if k in s:
            return v
    return 0.6


class BasketballService:
    def __init__(self, odds_provider=None, data: Optional[NbaData] = None,
                 params: Optional[bb.NbaParams] = None, get=_get):
        self.data = data or NbaData()
        self.odds_provider = odds_provider
        self.light = False   # лёгкий снимок: только ML/totals/spreads, без половин/четвертей/ИТБ
        self.params = params or bb.NbaParams()
        self.get = get
        self._model = None
        self._av = None
        self._day = None
        self._odds = None
        self._odds_ts = 0.0
        self._games: List[NbaGame] = []
        self._avg: Optional[Dict[str, Tuple[float, float]]] = None
        # {pid: (ср. очки+передачи, ср. usage proxy)} по сыгранным матчам сезона

    # ------------------------------------------------------------ модель
    def model(self) -> Tuple[bb.NbaModel, bb.Availability]:
        today = datetime.now(timezone.utc).date().isoformat()
        if self._model is None or self._day != today:
            games = self.data.history(seasons_back=2)
            self._games = games
            self._model = bb.NbaModel(games, today + "T23:59", self.params)
            av = bb.Availability()
            tot: Dict[str, List[float]] = {}
            t = self.data.today()
            since = date(t.year - 1 if t.month >= 9 else t.year - 2, 10, 1).isoformat()
            for g in games:
                if g.date < since:
                    continue
                try:
                    bx = self.data.boxscore(g)
                except Exception:
                    continue
                for team in (g.home, g.away):
                    if team in bx:
                        av.update(team, bx[team])
                        for r in bx[team]:
                            if r.played:
                                s = tot.setdefault(r.pid, [0.0, 0.0, 0.0])
                                s[0] += r.pts + r.ast
                                s[1] += r.usg
                                s[2] += 1
            self._avg = {p: (s[0] / s[2], s[1] / s[2]) for p, s in tot.items()
                         if s[2] >= 3}
            self._av = av
            self._day = today
        return self._model, self._av

    def _star_out_reduction(self, absent: List[Absence]) -> float:
        """ТЗ: игрок со Usage Rate >25% точно пропускает -> тотал команды
        минус его средние очки + передачи."""
        red = 0.0
        for a in absent:
            if a.play != 0 or not a.pid:
                continue
            avg = (self._avg or {}).get(a.pid)
            if avg and avg[1] > 25.0:
                red += avg[0]
        return red

    def _team_total_bets(self, v: BView, model, g: NbaGame) -> None:
        """Инд. тоталы по линиям Пари/Фонбета: честная вероятность — из модели
        (у Pinnacle этого рынка нет, поэтому в совет не идут — sharp()=False).
        Пишутся в журнал и лабораторию: меряем рынок, прежде чем советовать,
        как когда-то COMBO. team1 у Пари — хозяева (как в НХЛ)."""
        seen = {b.key for b in v.bets}
        for odds in (getattr(v, "ru_odds", {}) or {}).values():
            for side_key, side in (("team1", "home"), ("team2", "away")):
                team = g.home if side == "home" else g.away
                for ln in (odds.get(side_key) or {}):
                    key = ("team", side, "over", float(ln))
                    if key in seen:
                        continue
                    seen.add(key)
                    p = model.p_team_over(v.model, float(ln), side)
                    v.bets.append(HBet(f"ИТБ {team} {float(ln):g}", p, None, None, p, key))

    def upcoming(self, days: int = 2) -> List[NbaGame]:
        return self.data.upcoming(days)

    def game(self, game_id: int, days: int = 3) -> Optional[NbaGame]:
        return next((g for g in self.upcoming(days) if g.id == game_id), None)

    def find(self, home: str, away: str, days: int = 3) -> Optional[NbaGame]:
        best, score = None, 0.0
        for g in self.upcoming(days):
            sh = max(tm.similarity(home, g.home), tm.similarity(home, g.home_abbr))
            sa = max(tm.similarity(away, g.away), tm.similarity(away, g.away_abbr))
            if sh >= 0.6 and sa >= 0.6 and sh + sa > score:
                best, score = g, sh + sa
        return best

    # ------------------------------------------------------------ состав
    def _roster(self, abbr: str) -> Optional[set]:
        try:
            js = self.get(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
                          f"teams/{abbr.lower()}/roster")
        except Exception:
            return None
        ids = {str(a.get("id")) for a in js.get("athletes") or [] if a.get("id")}
        return ids or None

    def _injuries(self, g: NbaGame) -> Dict[str, Dict[str, tuple]]:
        """{команда: {id игрока: (имя, статус)}} из сводки матча ESPN."""
        try:
            js = self.get(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
                          f"summary?event={g.id}")
        except Exception:
            return {}
        out = {}
        for t in js.get("injuries") or []:
            team = (t.get("team") or {}).get("displayName", "")
            out[team] = {str((i.get("athlete") or {}).get("id")):
                         ((i.get("athlete") or {}).get("displayName", ""), i.get("status") or "")
                         for i in t.get("injuries") or []}
        return out

    def lineup_shift(self, av: bb.Availability, team: str, abbr: str,
                     injuries: Dict[str, tuple]) -> Tuple[float, List[Absence]]:
        """Сдвиг силы команды: Σ вклад · (ожидаемый выход − обычная доступность)."""
        usual = av.avail.get(team, {})
        roster = self._roster(abbr)
        players = set(usual) | (roster or set())
        x, absent = 0.0, []
        for p in players:
            v = av.value(p)
            if roster is not None and p not in roster:
                e = 0.0                      # ушёл из команды
            elif p in injuries:
                e = _play(injuries[p][1])
            else:
                e = 1.0
            x += v * (e - usual.get(p, 0.0))
            if p in injuries and v >= 3:
                absent.append(Absence(injuries[p][0], injuries[p][1], v, e, p))
        absent.sort(key=lambda a: -a.value)
        return x, absent

    # ------------------------------------------------------------ линия
    def odds(self) -> list:
        if self.odds_provider is None:
            return []
        if self._odds is not None and time.time() - self._odds_ts < 1800:
            return self._odds
        try:
            self._odds = self.odds_provider.events(SPORT_KEY, markets="h2h,spreads,totals")
        except Exception:
            self._odds = []
        self._odds_ts = time.time()
        return self._odds

    def _line_for(self, g: NbaGame):
        best, score = None, 0.0
        for e in self.odds():
            sh, sa = tm.similarity(g.home, e.home), tm.similarity(g.away, e.away)
            if sh >= 0.75 and sa >= 0.75 and sh + sa > score:
                best, score = e, sh + sa
        return best

    # ------------------------------------------------------------ разбор
    def analyze(self, g: NbaGame, with_odds: bool = True) -> BView:
        model, av = self.model()
        info = bb.rest_info(self._games + [g])
        bh, ba, dh, da = info.get(g.id, (False, False, 999, 999))
        m = model.predict(g.home, g.away, bh, ba)
        # плотность календаря (ТЗ): 3-й матч за 4 ночи -> тотал команды −5%
        dense_h = dense_a = False
        try:
            dens = bb.schedule_density(self._games + [g])
            gd = bb._d(g.start) if len(g.start) >= 10 else bb._d(g.date)
            dense_h = gd in dens.get(g.home, set())
            dense_a = gd in dens.get(g.away, set())
        except Exception:
            pass
        if dense_h:
            m["pts_home"] *= (1 - bb.DENSITY_PENALTY)
        if dense_a:
            m["pts_away"] *= (1 - bb.DENSITY_PENALTY)
        if dense_h or dense_a:
            m["margin"] = m["pts_home"] - m["pts_away"]
            m["total"] = m["pts_home"] + m["pts_away"]
            m["p_home"] = bb._phi(m["margin"] / m["sigma"])
        # rest advantage (ТЗ): соперник вчера играл, команда отдыхала 3+ дня -> +2
        rest_adv = None
        if dh >= bb.REST_ADV_DAYS and ba:
            m["pts_home"] += bb.REST_ADV_PTS
            m["margin"] += bb.REST_ADV_PTS
            m["total"] += bb.REST_ADV_PTS
            m["p_home"] = bb._phi(m["margin"] / m["sigma"])
            rest_adv = f"💤 {g.home} отдыхала {dh}+ дней против вчерашней игры {g.away}: " \
                       f"+{bb.REST_ADV_PTS:g} очка"
        elif da >= bb.REST_ADV_DAYS and bh:
            m["pts_away"] += bb.REST_ADV_PTS
            m["margin"] -= bb.REST_ADV_PTS
            m["total"] += bb.REST_ADV_PTS
            m["p_home"] = bb._phi(m["margin"] / m["sigma"])
            rest_adv = f"💤 {g.away} отдыхала {da}+ дней против вчерашней игры {g.home}: " \
                       f"+{bb.REST_ADV_PTS:g} очка"
        inj = self._injuries(g)
        xh, ah = self.lineup_shift(av, g.home, g.home_abbr, inj.get(g.home, {}))
        xa, aa = self.lineup_shift(av, g.away, g.away_abbr, inj.get(g.away, {}))
        m["margin"] += BETA * (xh - xa)
        m["total"] += GAMMA * (xh + xa)
        # ТЗ: звезда (usage >25%) точно out -> тотал команды минус её очки+передачи
        red_h, red_a = self._star_out_reduction(ah), self._star_out_reduction(aa)
        if red_h:
            m["pts_home"] -= red_h
            m["total"] -= red_h
        if red_a:
            m["pts_away"] -= red_a
            m["total"] -= red_a
        m["p_home"] = bb._phi(m["margin"] / m["sigma"])
        try:   # адаптивная калибровка: поправка мнения модели по CLV real_bets
            from . import calibration
            calibration.apply_basketball(m)
        except Exception as e:
            print(f"calibration: {e}")
        v = BView(g, m, absent=(ah, aa), b2b=(bh, ba), rest_adv=rest_adv,
                  star_out=(red_h, red_a), dense=(dense_h, dense_a))
        try:
            from . import context
            v.context_lines = context.game_context(self._games or [],
                                                   g.home, g.away, g.start,
                                                   win_pts=1, draw_pts=0)
        except Exception:
            v.context_lines = []
        try:
            from . import profiles
            v.profile_lines = profiles.profile_lines(self._games or [], g.home, g.away,
                                                     g.start, win_pts=1, draw_pts=0)
        except Exception:
            v.profile_lines = []
        v.shift_total = BETA * (xh - xa)        # ротация: сдвиг разницы очков
        e = self._line_for(g) if with_odds else None
        if e is None:
            v.warnings.append("линия ещё не выставлена — пока только модель, ставку не "
                              "рекомендую; загляни ближе к матчу")
            return v
        fair, best, avg = e.fair or {}, e.odds or {}, e.avg or {}
        pin = (getattr(e, "per_book", None) or {}).get("pinnacle") or {}
        # except-блоки ниже используют `as e` и удаляют имя e из scope —
        # сохраняем нужное заранее (иначе UnboundLocalError после любой ошибки)
        _event_id, _per_book = e.event_id, getattr(e, "per_book", {}) or {}
        ml = fair.get("ml") or {}
        if ml.get("home") and ml.get("away"):
            pml = pin.get("ml") or {}
            p = remove_margin_shin(pml) if pml.get("home") and pml.get("away") \
                else remove_margin(ml)   # Shin — только для линии Pinnacle
            v.line["ml"] = p
            try:   # адаптивный blend: p_home к Shin-линии по весу CLV
                from . import calibration
                calibration.blend_basketball(v)
            except Exception as ex:
                print(f"blend: {ex}")
            for side, lbl, mp in (("home", f"Победа {g.home}", m["p_home"]),
                                  ("away", f"Победа {g.away}", 1 - m["p_home"])):
                v.bets.append(HBet(lbl, p[side], (best.get("ml") or {}).get(side),
                                   (avg.get("ml") or {}).get(side), mp, ("ml", side)))
            gap = m["p_home"] - p["home"]
            if abs(gap) >= DISAGREE:
                who = g.home if gap > 0 else g.away
                v.warnings.append(f"модель выше линии на {abs(gap) * 100:.0f} п.п. за «{who}» — "
                                  "на истории линия точнее (составы, отдых, мотивация); "
                                  "против линии не ставлю")
        sp = fair.get("spreads") or {}
        for pt, price in (sp.get("home") or {}).items():
            opp = (sp.get("away") or {}).get(f"{-float(pt):g}")
            if not opp:
                continue
            psp = (pin.get("spreads") or {}).get("home") or {}
            popp = (pin.get("spreads") or {}).get("away") or {}
            pa, pb = psp.get(pt), popp.get(f"{-float(pt):g}")
            if pa and pb:
                p = remove_margin_shin({"h": pa, "a": pb})
            else:
                p = remove_margin({"h": price, "a": opp})
            if not LINE_MIN <= p["h"] <= LINE_MAX:
                continue                       # экзотику не показываем
            v.line.setdefault("spread", (float(pt), p["h"]))
            ph = model.p_cover(m, float(pt))
            for side, team, point, pp, mp in (("home", g.home, pt, p["h"], ph),
                                              ("away", g.away, f"{-float(pt):g}", p["a"], 1 - ph)):
                v.bets.append(HBet(f"Фора {team} {float(point):+g}", pp,
                                   ((best.get("spreads") or {}).get(side) or {}).get(point),
                                   ((avg.get("spreads") or {}).get(side) or {}).get(point),
                                   mp, ("spreads", side, point)))
        for ln, sides in (fair.get("totals") or {}).items():
            if not (sides.get("over") and sides.get("under")):
                continue
            pt = (pin.get("totals") or {}).get(ln) or {}
            if pt.get("over") and pt.get("under"):
                p = remove_margin_shin({"over": pt["over"], "under": pt["under"]})
            else:
                p = remove_margin({"over": sides["over"], "under": sides["under"]})
            if not LINE_MIN <= p["over"] <= LINE_MAX:
                continue
            v.line.setdefault("total", (float(ln), p["over"]))
            mo = model.p_over(m, float(ln))
            bt, at = (best.get("totals") or {}).get(ln) or {}, (avg.get("totals") or {}).get(ln) or {}
            v.bets.append(HBet(f"ТБ {ln}", p["over"], bt.get("over"), at.get("over"), mo,
                               ("totals", "over", ln)))
            v.bets.append(HBet(f"ТМ {ln}", p["under"], bt.get("under"), at.get("under"),
                               1 - mo, ("totals", "under", ln)))
        doubt = [a for a in ah + aa if a.value >= KEY_PLAYER and 0 < a.play < 1]
        for b in v.bets:
            if b.ev is None or b.ev < MIN_EV or b.prob < MIN_PROB:
                continue
            if b.model is not None and b.model < b.prob - MODEL_SLACK:
                continue
            conf = "средняя" if b.ev >= 0.02 else "низкая"
            if doubt:
                conf = f"низкая (под вопросом: {', '.join(a.name for a in doubt[:2])})"
            v.picks.append((b, conf))
        v.picks.sort(key=lambda x: (not x[1].startswith("средняя"), -(x[0].ev or 0)))
        v.picks = v.picks[:2]
        priced = [b for b in v.bets if b.best]
        if priced:
            v.likely = max(priced, key=lambda b: b.prob)
        v.per_book = _per_book
        try:   # кэфы Пари/Фонбета (бесплатно)
            from . import us_ru
            us_ru.attach(v, "basketball")
            if not self.light:
                self._team_total_bets(v, model, g)   # ИТБ НБА: линии Пари -> вероятности модели
                us_ru.attach(v, "basketball")        # цены на добавленные исходы

            def conf_of(b, ev):
                c = "средняя" if ev >= 0.02 else "низкая"
                if doubt:
                    c = f"низкая (под вопросом: {', '.join(a.name for a in doubt[:2])})"
                return c
            us_ru.repick(v, conf_of)
        except Exception as e:
            print(f"ru: {e}")
        try:   # ролевые метки: анти-роль снимает с совета, золотая — пометка
            from . import roles
            roles.apply_to_view(v, "basketball", g.home, g.away)
        except Exception as e:
            print(f"roles: {e}")
        try:   # бумажная ставка footy (без кредитов)
            from . import paper
            paper.record_us("basketball", v)
        except Exception as e:
            print(f"paper: {e}")
        if not self.light:
            try:   # доп. рынки Pinnacle (ИТБ/половины/четверти) — для премиум-кандидатов
                from . import extra_markets
                v.extra = extra_markets.collect(v, "basketball", self.odds_provider,
                                                _event_id,
                                                full=getattr(self, "extra_full", False))
            except Exception as e:
                print(f"extra markets: {e}")
        try:   # виртуальный банк (доп. рынки берёт из extra_lines — после collect)
            from . import vbank
            vbank.record_us("basketball", v)
        except Exception as e:
            print(f"vbank: {e}")
        return v


def _absent_line(team: str, absent: list) -> Optional[str]:
    if not absent:
        return None
    items = []
    for a in absent[:4]:
        st = "не сыграет" if a.play == 0 else f"{a.status.lower()} ~{a.play * 100:.0f}%"
        items.append(f"{_esc(a.name)} ({st})")
    return f"🚑 {_esc(team)}: " + ", ".join(items)


def render(v: BView) -> str:
    from . import style as st
    from .hockey_service import bet_verdict
    g, m = v.game, v.model
    lines = [f"🏀 <b>{_esc(g.home)} — {_esc(g.away)}</b>",
             f"🇺🇸 NBA · 🕒 {st.msk(g.start)} МСК", ""]
    ml, spr, tot = v.line.get("ml"), v.line.get("spread"), v.line.get("total")
    if ml or spr or tot:
        parts = []
        if ml:
            parts.append(f"П1 <b>{_pct(ml['home'])}</b> · П2 <b>{_pct(ml['away'])}</b>")
        if spr:
            parts.append(f"фора хозяев {spr[0]:+g}")
        if tot:
            parts.append(f"тотал {tot[0]:g}")
        lines.append("📊 " + " · ".join(parts))
    ph, pa = (m["total"] + m["margin"]) / 2, (m["total"] - m["margin"]) / 2
    lines.append(f"<i>модель (с учётом состава): {m['p_home'] * 100:.0f}·{(1 - m['p_home']) * 100:.0f}</i>")
    lines.append(f"🏀 Счёт ≈ {ph:.0f} : {pa:.0f} · разница {m['margin']:+.1f} · тотал {m['total']:.0f}")
    extra = []
    for team, ab in ((g.home, v.absent[0]), (g.away, v.absent[1])):
        s = _absent_line(team, ab)
        if s:
            extra.append(s)
    b2b = [team for team, f in ((g.home, v.b2b[0]), (g.away, v.b2b[1])) if f]
    if b2b:
        extra.append(f"😴 Вчера играли (тотал −3, фора −1.5): {', '.join(_esc(x) for x in b2b)}")
    dense = [team for team, f in ((g.home, v.dense[0]), (g.away, v.dense[1])) if f]
    if dense:
        extra.append(f"📅 Плотный календарь (3 матча за 4 ночи, тотал −5%): "
                     f"{', '.join(_esc(x) for x in dense)}")
    if v.rest_adv:
        extra.append(_esc(v.rest_adv))
    sh, sa = v.star_out
    if sh or sa:
        parts = []
        if sh:
            parts.append(f"{_esc(g.home)} −{sh:.0f}")
        if sa:
            parts.append(f"{_esc(g.away)} −{sa:.0f}")
        extra.append("🚑 звёзды out (usage >25%): тотал " + ", ".join(parts))
    if extra:
        lines += [""] + extra
    for cl in getattr(v, "context_lines", []) or []:
        lines.append(cl)
    for pl in getattr(v, "profile_lines", []) or []:
        lines.append(pl)
    shift = getattr(v, "shift_total", None)
    if shift:
        lines.append(f"🔄 ротация: сдвиг разницы {shift:+.1f} очка")
    lines += ["", st.DIV] + bet_verdict(v) + [st.DIV]
    from .us_ru import lines as ru_lines
    lines += ru_lines(v)
    for w in v.warnings:
        lines.append(f"⚠️ {_esc(w)}")
    lines.append("<i>💡 Линия в NBA точнее модели — советую только когда цена выше честной. "
                 "Статусы травм проверь за час до игры.</i>")
    from .ru_names import ru
    text = "\n".join(lines)
    for n in sorted((g.home, g.away), key=len, reverse=True):
        text = text.replace(_esc(n), _esc(ru(n)))
    return text
