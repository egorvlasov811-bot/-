"""NHL для бота: ближайшие матчи, модель, линия и разбор «как вручную».

Правила те же, что в футболе: итог — честная линия (Pinnacle или среднее без
маржи), модель — второе мнение. Ставка — только если лучший кэф выше честного
(EV ≥ +1%), шанс ≥ 35% и модель не против (≥ линия − 3 п.п.). У хоккея одно
второе мнение (модель), поэтому уверенность — максимум «средняя».

Линия: The Odds API icehockey_nhl, рынки h2h (победа с ОТ) + totals + spreads
(фора ±1.5) — 3 кредита за запрос, кэш 30 минут, только по запросу.
"""

from __future__ import annotations

import os

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from . import hockey as hk
from . import teams as tm
from .data.goalies import LEAGUE_SV, Goalie, GoalieSource, played_on
from .data.nhl import NhlData, NhlGame
from .value import remove_margin, remove_margin_shin

MSK = timezone(timedelta(hours=3))
SPORT_KEY = "icehockey_nhl"
MIN_EV, MIN_PROB, MODEL_SLACK, DISAGREE = 0.01, 0.35, 0.03, 0.08

_PERIOD_SHARE: dict = {}          # доли голов по периодам из архива (кэш)


def _period_shares(data) -> dict:
    """Доли голов 1/2/3 периодов по локальному архиву (для ТБ 0.5 периодов)."""
    if _PERIOD_SHARE:
        return _PERIOD_SHARE
    import glob
    import json as _json
    import os
    tot = {1: 0, 2: 0, 3: 0}
    for path in sorted(glob.glob(os.path.join(data.dir, "nhl", "20*.json")))[-150:]:
        try:
            d = _json.load(open(path))
        except Exception:
            continue
        for g in d.get("games") or []:
            if g.get("gameType") != 2 or g.get("gameState") != "OFF":
                continue
            for goal in g.get("goals") or []:
                p = (goal.get("periodDescriptor") or {}).get("number")
                if p in tot:
                    tot[p] += 1
    s = sum(tot.values()) or 1
    _PERIOD_SHARE.update({p: tot[p] / s for p in tot})
    return _PERIOD_SHARE


@dataclass
class HBet:
    label: str
    prob: float
    best: Optional[float]
    avg: Optional[float]
    model: Optional[float]
    key: tuple
    ru: Optional[float] = None       # кэф Пари/Фонбета
    ru_book: str = ""

    @property
    def ev(self) -> Optional[float]:
        return None if not self.best else self.prob * self.best - 1


@dataclass
class HView:
    game: NhlGame
    model: dict
    line: dict = field(default_factory=dict)
    bets: List[HBet] = field(default_factory=list)
    picks: List[tuple] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    likely: Optional[HBet] = None
    goalies: Optional[tuple] = None   # (вратарь хозяев, вратарь гостей)
    b2b: tuple = (False, False)       # играли ли хозяева/гости накануне
    fitted: bool = False              # рынки осн. времени подогнаны под Pinnacle
    reg_lams: Optional[tuple] = None  # λ хозяев/гостей за 60 минут по линии
    ot_home: Optional[float] = None   # доля побед хозяев в ОТ — для SGP joint
    sgp_matrix: Optional[list] = None # матрица счёта 60 минут — для same-game joint


class HockeyService:
    def __init__(self, odds_provider=None, data: Optional[NhlData] = None,
                 params: Optional[hk.HockeyParams] = None,
                 goalies: Optional[GoalieSource] = None, moneypuck=None):
        self.data = data or NhlData()
        self.goalies = goalies if goalies is not None else GoalieSource()
        if moneypuck is None:   # FOOTY_MONEYPUCK='' — выключено (тесты)
            from .data.moneypuck import MoneyPuck
            moneypuck = MoneyPuck() if os.environ.get("FOOTY_MONEYPUCK", "1") else False
        self.moneypuck = moneypuck
        self.odds_provider = odds_provider
        self.light = False   # лёгкий снимок: только ML/totals/spreads, без периодов/ИТБ
        self.params = params or hk.HockeyParams()
        self._model = None
        self._model_day = None
        self._odds = None
        self._odds_ts = 0.0

    # ------------------------------------------------------------ модель
    def model(self) -> hk.HockeyModel:
        today = datetime.now(timezone.utc).date().isoformat()
        if self._model is None or self._model_day != today:
            games = self.data.history(seasons_back=3)
            self.params.ot_home = hk.estimate_ot_home(games)
            self._model = hk.HockeyModel(games, today + "T23:59", self.params)
            self._model_day = today
        return self._model

    def _period_bets(self, v: HView) -> None:
        """ТБ 0.5 в 1/2/3 периодах: P(гол в периоде) по Пуассону с периодной
        долей голов из архива; цена — Пари/Фонбет (дочерние события периодов).
        Pinnacle рынок не даёт — в совет не идёт (sharp()=False), честная
        цена — из модели, сверяй глазами."""
        ru = getattr(v, "ru_odds", None) or {}
        best: dict = {}
        for odds in ru.values():
            for p, tots in (odds.get("periods") or {}).items():
                pr = (tots.get("0.5") or {}).get("over")
                if pr and pr > best.get(p, (0, ""))[0]:
                    best[p] = (pr, odds and self._book_of(ru, odds))
        if not best:
            return
        import math
        m = v.model
        lam_m = sum(v.reg_lams) if v.reg_lams else m["lam_home"] + m["lam_away"]
        shares = _period_shares(self.data)
        for p in ("1", "2", "3"):
            if p not in best:
                continue
            key = ("ptot", p, "over", "0.5")
            if any(b.key == key for b in v.bets):
                continue
            lam_p = lam_m * shares.get(int(p), 1 / 3)
            prob = 1 - math.exp(-lam_p)
            b = HBet(f"ТБ 0.5 {p}-го периода", prob, None, None, prob, key)
            b.ru, b.ru_book = best[p]
            v.bets.append(b)

    @staticmethod
    def _book_of(ru: dict, odds: dict) -> str:
        for book, o in ru.items():
            if o is odds:
                return book
        return "pari"

    def upcoming(self, days: int = 2) -> List[NhlGame]:
        return self.data.upcoming(days)

    def game(self, game_id: int, days: int = 3) -> Optional[NhlGame]:
        return next((g for g in self.upcoming(days) if g.id == game_id), None)

    def find(self, home: str, away: str, days: int = 3) -> Optional[NhlGame]:
        best, score = None, 0.0
        for g in self.upcoming(days):
            sh = max(tm.similarity(home, g.home), tm.similarity(home, g.home_abbr))
            sa = max(tm.similarity(away, g.away), tm.similarity(away, g.away_abbr))
            if sh >= 0.6 and sa >= 0.6 and sh + sa > score:
                best, score = g, sh + sa
        return best

    # ------------------------------------------------------------ спецбригады
    def _special_teams(self, g: NhlGame):
        """(pp, pk) хозяев и гостей из standings NHL API (кэш на день).
        Поля не найдены / ошибка сети -> None — поправка не применяется."""
        today = datetime.now(timezone.utc).date().isoformat()
        if getattr(self, "_st_day", None) != today:
            self._st, self._st_day = {}, today
            try:
                js = self.data.get("https://api-web.nhle.com/v1/standings/now")
                for row in js.get("standings") or []:
                    abbr = ((row.get("teamAbbrev") or {}).get("default")
                            or (row.get("teamAbbrev") or {}))
                    stats = row.get("teamStats") or row
                    pp = pk = None
                    for k in ("ppPct", "powerPlayPct", "ppPercentage"):
                        if stats.get(k) is not None:
                            pp = float(stats[k]); break
                    for k in ("pkPct", "penaltyKillPct", "pkPercentage"):
                        if stats.get(k) is not None:
                            pk = float(stats[k]); break
                    if pp is not None and pk is not None:
                        self._st[str(abbr)] = (pp, pk)
            except Exception:
                self._st = {}
        def of(name, abbr):
            for key in (abbr, name):
                if key in self._st:
                    return self._st[key]
            return (None, None)
        sh, sa = of(g.home, g.home_abbr), of(g.away, g.away_abbr)
        return (*sh, *sa)

    # ------------------------------------------------------------ линия
    def odds(self) -> list:
        if self.odds_provider is None:
            return []
        if self._odds is not None and time.time() - self._odds_ts < 1800:
            return self._odds
        try:
            self._odds = self.odds_provider.events(SPORT_KEY, markets="h2h,totals,spreads")
        except Exception:
            self._odds = []
        self._odds_ts = time.time()
        return self._odds

    def _line_for(self, g: NhlGame):
        best, score = None, 0.0
        for e in self.odds():
            sh, sa = tm.similarity(g.home, e.home), tm.similarity(g.away, e.away)
            if sh >= 0.75 and sa >= 0.75 and sh + sa > score:
                best, score = e, sh + sa
        return best

    # ------------------------------------------------------------ вратари
    def context(self, v: HView) -> None:
        """Стартовые вратари и back-to-back (ошибки источников не мешают разбору)."""
        g = v.game
        try:
            d = (datetime.fromisoformat(g.start.replace("Z", "+00:00"))
                 - timedelta(hours=6)).date()   # дата NHL — по восточному времени
        except ValueError:
            return
        try:
            v.goalies = self.goalies.for_game(g.home, g.away, d)
        except Exception:
            v.goalies = None
        for gk in (v.goalies or ()):
            if gk is None or not self.moneypuck:
                continue
            try:
                x = self.moneypuck.goalie(gk.name)
            except Exception:
                x = None
            if x:
                gk.gsax, gk.gsax60 = x["gsax"], x["gsax60"]
        try:
            prev = self.data.day(d - timedelta(days=1))
            v.b2b = (played_on(prev, g.home), played_on(prev, g.away))
        except Exception:
            pass

    def _goalie_doubt(self, v: HBet, side: Optional[str], view: HView) -> Optional[str]:
        """Почему ставку нельзя считать «средней» из-за вратарей (или None)."""
        gl = view.goalies
        sides = ("home", "away") if side is None else (side,)
        if not gl:
            return "стартовые вратари неизвестны"
        for s in sides:
            gk: Optional[Goalie] = gl[0 if s == "home" else 1]
            if gk is None or not gk.confirmed:
                return "вратарь не подтверждён"
            if side is not None and gk.sv is not None and gk.games >= 5 \
                    and gk.sv < LEAGUE_SV - 0.010:
                return f"у {gk.name} {gk.sv:.3f} отражённых — ниже среднего"
            if side is not None and gk.gsax60 is not None and gk.gsax60 <= GSAX60_WEAK:
                return f"у {gk.name} GSAx {gk.gsax60:+.2f} за 60 мин (MoneyPuck) — ниже ожидаемого"
        return None

    def _reg_bets(self, v: HView, e) -> None:
        """Рынки ОСНОВНОГО времени (как их считают Пари/Фонбет): λ команд
        подгоняются под победу с ОТ и главный тотал Pinnacle, остальное — из
        матрицы счёта 60 минут. Без линии Pinnacle не считаем."""
        pin = (getattr(e, "per_book", None) or {}).get("pinnacle") or {}
        ml = pin.get("ml") or {}
        if not (ml.get("home") and ml.get("away")):
            return
        p_ml = remove_margin_shin({"home": ml["home"], "away": ml["away"]})["home"]
        tot = None
        for ln, sd in (pin.get("totals") or {}).items():
            if sd.get("over") and sd.get("under"):
                po = remove_margin_shin({"over": sd["over"], "under": sd["under"]})["over"]
                if tot is None or abs(po - 0.5) < abs(tot[1] - 0.5):
                    tot = (float(ln), po)
        mdl, m, g = self.model(), v.model, v.game
        lh, la = hk.fit_to_line(mdl, m["lam_home"], m["lam_away"], p_ml, tot)
        fair = hk.reg_markets(mdl.matrix(lh, la))
        own = hk.reg_markets(mdl.matrix(m["lam_home"], m["lam_away"]))
        v.fitted, v.reg_lams = True, (lh, la)
        for key, p in fair.items():
            v.bets.append(HBet(hk.reg_label(key, g.home, g.away), p, None, None,
                               own.get(key), key))

    # ------------------------------------------------------------ разбор
    def analyze(self, g: NhlGame, with_odds: bool = True) -> HView:
        st = self._special_teams(g)
        mdl = self.model()
        if st and hasattr(mdl, "probs_with_special_teams"):
            m = mdl.probs_with_special_teams(g.home, g.away, *st)
        else:
            m = mdl.probs(g.home, g.away)
        v = HView(g, m)
        if st and hasattr(mdl, "probs_with_special_teams"):
            d = hk.special_teams_delta(*st)
            if d:
                who = g.home if d > 0 else g.away
                v.warnings.append(f"⚡ спецбригады: разница PP%+PK% > "
                                  f"{hk.SPECIAL_TEAMS_MIN_PP:g} п.п. — бонус «{who}» "
                                  f"(λ {abs(d):.2f})")
        self.context(v)
        try:   # star_out / goalie PROJECTED / b2b — к мнению модели до сверки с линией
            from . import hockey_factors
            hockey_factors.apply(v)
        except Exception as e:
            print(f"factors: {e}")
        try:   # адаптивная калибровка: поправка мнения модели по CLV real_bets
            from . import calibration
            calibration.apply_hockey(v)
        except Exception as e:
            print(f"calibration: {e}")
        try:
            from . import context
            v.context_lines = context.game_context(self.data.history(seasons_back=3),
                                                   g.home, g.away, g.start)
        except Exception:
            v.context_lines = []
        try:
            from . import profiles
            v.profile_lines = profiles.profile_lines(self.data.history(seasons_back=3),
                                                     g.home, g.away, g.start)
        except Exception:
            v.profile_lines = []
        e = self._line_for(g) if with_odds else None
        if e is None:
            v.warnings.append("линия ещё не выставлена (обычно появляется за сутки) — "
                              "пока только модель, ставку не рекомендую; загляни ближе к матчу")
            return v
        fair, best, avg = e.fair or {}, e.odds or {}, e.avg or {}
        pin = (getattr(e, "per_book", None) or {}).get("pinnacle") or {}
        # except-блоки ниже используют `as e` и удаляют имя e из scope —
        # сохраняем нужное заранее (иначе UnboundLocalError после любой ошибки)
        _event_id, _per_book = e.event_id, getattr(e, "per_book", None)
        ml = fair.get("ml") or {}
        if ml.get("home") and ml.get("away"):
            pml = pin.get("ml") or {}
            p = remove_margin_shin(pml) if pml.get("home") and pml.get("away") \
                else remove_margin(ml)   # Shin — только для линии Pinnacle
            v.line["ml"] = p
            for side, lbl in (("home", f"Победа {g.home} (с ОТ)"), ("away", f"Победа {g.away} (с ОТ)")):
                v.bets.append(HBet(lbl, p[side], (best.get("ml") or {}).get(side),
                                   (avg.get("ml") or {}).get(side), m[f"ml_{side}"],
                                   ("ml", side)))
            gap = m["ml_home"] - p["home"]
            if abs(gap) >= DISAGREE:
                who = g.home if gap > 0 else g.away
                v.warnings.append(f"модель выше линии на {abs(gap) * 100:.0f} п.п. за «{who}» — "
                                  "линия, скорее всего, знает больше (вратари, травмы, "
                                  "back-to-back); на мнение модели против линии не ставлю")
        for ln, sides in (fair.get("totals") or {}).items():
            line = float(ln)
            if abs((line % 1) - 0.5) > 1e-9 or not (sides.get("over") and sides.get("under")):
                continue
            pt = (pin.get("totals") or {}).get(ln) or {}
            if pt.get("over") and pt.get("under"):
                p = remove_margin_shin({"over": pt["over"], "under": pt["under"]})
            else:
                p = remove_margin({"over": sides["over"], "under": sides["under"]})
            v.line[f"total_{ln}"] = p
            mo = m.get(f"over_{line:g}")
            bt, at = (best.get("totals") or {}).get(ln) or {}, (avg.get("totals") or {}).get(ln) or {}
            v.bets.append(HBet(f"ТБ {ln}", p["over"], bt.get("over"), at.get("over"), mo,
                               ("totals", "over", ln)))
            v.bets.append(HBet(f"ТМ {ln}", p["under"], bt.get("under"), at.get("under"),
                               None if mo is None else 1 - mo, ("totals", "under", ln)))
        sp = fair.get("spreads") or {}
        for side, pts in sp.items():
            other = "away" if side == "home" else "home"
            for pt, price in pts.items():
                opp = (sp.get(other) or {}).get(f"{-float(pt):g}")
                if not opp or abs(abs(float(pt)) - 1.5) > 1e-9:
                    continue
                psp = (pin.get("spreads") or {}).get(side) or {}
                popp = (pin.get("spreads") or {}).get(other) or {}
                pa, pb = psp.get(pt), popp.get(f"{-float(pt):g}")
                if pa and pb:
                    p = remove_margin_shin({"a": pa, "b": pb})["a"]
                else:
                    p = remove_margin({"a": price, "b": opp})["a"]
                team = g.home if side == "home" else g.away
                mkey = f"pl_{side}_{'m15' if float(pt) < 0 else 'p15'}"
                v.bets.append(HBet(f"Фора {team} {float(pt):+g}", p,
                                   ((best.get("spreads") or {}).get(side) or {}).get(pt),
                                   ((avg.get("spreads") or {}).get(side) or {}).get(pt),
                                   m.get(mkey), ("spreads", side, pt)))
        try:
            self._reg_bets(v, e)
        except Exception as ex:
            print(f"reg: {ex}")
        try:   # адаптивный blend: мнение модели к Shin-линии по весу CLV
            from . import calibration
            calibration.blend_hockey(v)
        except Exception as ex:
            print(f"blend: {ex}")
        from .cards import _blocked_segments
        from .picks import group_of
        from .review import _bucket
        off = _blocked_segments()     # сегменты, снятые ежедневным разбором
        from .us_ru import cheap_total
        for b in v.bets:
            if b.ev is None or b.ev < MIN_EV or b.prob < MIN_PROB or cheap_total(b, b.ev):
                continue
            if off and f"{group_of(b.label)}|{_bucket(b.prob)}" in off:
                continue
            if b.model is not None and b.model < b.prob - MODEL_SLACK:
                continue
            conf = "средняя" if (b.ev >= 0.02 and b.model is not None) else "низкая"
            side = b.key[1] if b.key[0] in ("ml", "spreads") else None
            doubt = self._goalie_doubt(b, side, v)
            if doubt:
                conf = f"низкая ({doubt})"
            v.picks.append((b, conf))
        v.picks.sort(key=lambda x: (not x[1].startswith("средняя"), -(x[0].ev or 0)))
        v.picks = v.picks[:2]
        priced = [b for b in v.bets if b.best]
        if priced:
            v.likely = max(priced, key=lambda b: b.prob)
        v.per_book = _per_book
        try:   # кэфы Пари/Фонбета (бесплатно)
            from . import us_ru
            us_ru.attach(v, "hockey")
            if not self.light:
                self._period_bets(v)   # ТБ 0.5 по периодам (цены из линии Пари)

            def conf_of(b, ev):
                c = "средняя" if (ev >= 0.02 and b.model is not None) else "низкая"
                side = b.key[1] if b.key[0] in ("ml", "spreads", "reg1x2", "regdc", "regsp",
                                                  "team") else None
                side = side if side in ("home", "away") else None
                doubt = self._goalie_doubt(b, side, v)
                return f"низкая ({doubt})" if doubt else c
            us_ru.repick(v, conf_of)
        except Exception as e:
            print(f"ru: {e}")
        try:   # ролевые метки: анти-роль снимает с совета, золотая — пометка
            from . import roles
            roles.apply_to_view(v, "hockey", v.game.home, v.game.away)
        except Exception as e:
            print(f"roles: {e}")
        try:   # бумажная ставка footy (без кредитов)
            from . import paper
            paper.record_us("hockey", v)
        except Exception as e:
            print(f"paper: {e}")
        try:   # советы ✅/🟡 по цене Пари — в общий архив (утренний разбор, проверка перед матчем)
            from . import paper, picks
            from .value import min_price
            if paper.enabled():
                db = picks.connect()
                g = v.game
                for b, conf in v.picks:
                    if getattr(b, "ru", None):
                        picks.add_pick(db, source="footy", sport="hockey", home=g.home, away=g.away,
                                       kickoff=g.start, bet=b.label, prob=b.prob,
                                       need=min_price(b.prob), price=b.ru,
                                       book=getattr(b, "ru_book", "") or "pari",
                                       status="PLAY" if conf.startswith("можно") else "VALUE")
                # commit+close обязательно: открытый write-коннект держит
                # WAL-lock и валит collect/lab/vbank («database is locked»)
                db.commit()
                db.close()
        except Exception as e:
            print(f"nhl picks: {e}")
        try:   # лаборатория песочницы: все рынки осн. времени по цене Пари
            from . import paper, sandbox
            if paper.enabled():
                sandbox.lab_record_us(v)
        except Exception as e:
            print(f"lab: {e}")
        if not self.light:
            try:   # доп. рынки Pinnacle: ИТБ p1/p2 — все матчи, остальные — премиум
                from . import extra_markets
                v.extra = extra_markets.collect(v, "hockey", self.odds_provider,
                                                _event_id,
                                                full=getattr(self, "extra_full", False))
            except Exception as e:
                print(f"extra markets: {e}")
        try:   # виртуальный банк (доп. рынки берёт из extra_lines — после collect)
            from . import vbank
            v.ot_home = self.params.ot_home
            lh, la = v.reg_lams or (v.model["lam_home"], v.model["lam_away"])
            v.sgp_matrix = mdl.matrix(lh, la)
            vbank.record_us("hockey", v)
        except Exception as e:
            print(f"vbank: {e}")
        return v


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.0f}%"


def _esc(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def bet_verdict(v, where=lambda b: "") -> List[str]:
    """✅ советую / ❌ пропустить — общий блок для NHL и NBA."""
    from . import style as st
    from .value import min_price
    out = []
    if not v.bets:
        return ["❌ <b>ПРОПУСК</b> — линии нет, на одну модель не ставлю"]
    names = {"pari": "Пари", "fonbet": "Фонбет"}

    def price(b):
        return getattr(b, "pick_price", None) or b.best

    def at(b):
        bk = getattr(b, "pick_book", None)
        return f" ({names.get(bk, bk)})" if bk else where(b)
    for b, level in v.picks:
        ev = b.prob * price(b) - 1
        if level.startswith("можно"):
            out.append(f"🟡 <b>МОЖНО: {_esc(b.label)} @ {price(b):.2f}</b>{at(b)}")
            out.append(f"      шанс {_pct(b.prob)} · честно от {min_price(b.prob):.2f} · "
                       f"{ev * 100:+.0f}% — это маржа конторы; только одинаром")
            continue
        out.append(f"✅ <b>СОВЕТУЮ: {_esc(b.label)} @ {price(b):.2f}</b>{at(b)}")
        out.append(f"      шанс {_pct(b.prob)} · брать не ниже {min_price(b.prob):.2f} · "
                   f"{st.conf(level)}")
    if not v.picks:
        out.append("❌ <b>ПРОПУСК</b> — перевеса нет: цены ниже честных больше чем на маржу")
    b = v.likely
    if b and price(b) and all(b is not x for x, _ in v.picks):
        need = min_price(b.prob)
        if price(b) < need:
            out.append(f"❌ Не брать: {_esc(b.label)} @ {price(b):.2f}{at(b)} — шанс "
                       f"{_pct(b.prob)}, но кэф занижен (честно от {need:.2f})")
        else:
            out.append(f"⚪ {_esc(b.label)} @ {price(b):.2f}{at(b)} — самый вероятный "
                       f"({_pct(b.prob)}), брать не ниже {need:.2f}")
    fp = [x for x, _ in getattr(v, "foreign_picks", []) if x.best]
    if fp:
        out.append("<i>у зарубежных контор: " + "; ".join(
            f"{_esc(x.label)} @ {x.best:.2f}{where(x)}" for x in fp)
            + " — в Пари такой цены/ставки нет</i>")
    return out


def render(v: HView) -> str:
    from . import style as st
    from .data.oddsapi import best_book
    g, m = v.game, v.model
    lines = [f"🏒 <b>{_esc(g.home)} — {_esc(g.away)}</b>",
             f"🇺🇸 NHL · 🕒 {st.msk(g.start)} МСК", ""]
    ml = v.line.get("ml")
    if ml:
        tot = v.line.get("total_5.5") or v.line.get("total_6.5")
        tl = "5.5" if "total_5.5" in v.line else "6.5"
        lines.append(f"📊 П1 <b>{_pct(ml['home'])}</b> · П2 <b>{_pct(ml['away'])}</b> <i>(с ОТ)</i>"
                     + (f" · ТБ{tl} {_pct(tot['over'])}" if tot else ""))
    lines.append(f"<i>модель {m['ml_home'] * 100:.0f}·{m['ml_away'] * 100:.0f}; в осн. время "
                 f"{m['reg_home'] * 100:.0f}·{m['reg_tie'] * 100:.0f}·{m['reg_away'] * 100:.0f}</i>")
    lines.append(f"🏒 Голы ≈ {m['lam_home']:.1f} : {m['lam_away']:.1f} · ТБ5.5 {_pct(m['over_5.5'])}")
    gl = goalie_lines(v)
    if gl:
        lines += [""] + gl
    for cl in getattr(v, "context_lines", []) or []:
        lines.append(cl)
    for pl in getattr(v, "profile_lines", []) or []:
        lines.append(pl)
    per_book = getattr(v, "per_book", {}) or {}

    def where(b):
        bb = best_book(per_book, b.key[0], b.key[1], b.key[2] if len(b.key) > 2 else None) \
            if b.key and b.key[0] != "spreads" else None
        return f" ({_esc(bb[0])})" if bb else ""

    lines += ["", st.DIV] + bet_verdict(v, where) + [st.DIV]
    pt = [b for b in v.bets if b.key and b.key[0] == "ptot" and getattr(b, "ru", None)]
    if pt:
        pt.sort(key=lambda b: int(b.key[1]))
        seg = " · ".join(f"{int(b.key[1])}-й {b.prob * 100:.0f}% vs {b.ru:.2f} "
                         f"({b.prob * b.ru - 1:+.0%})" for b in pt)
        lines.append(f"⏱ ТБ 0.5 по периодам (модель vs Пари): {seg}")
    from .us_ru import lines as ru_lines
    rl = ru_lines(v)
    if rl:
        lines += rl + ["<i>у Пари исход, тоталы, форы и ИТБ — основное время; их честная "
                       "цена — из модели, подогнанной под победу и тотал Pinnacle</i>"]
    for w in v.warnings:
        lines.append(f"⚠️ {_esc(w)}")
    from .ru_names import ru
    text = "\n".join(lines)
    for n in sorted((g.home, g.away), key=len, reverse=True):
        text = text.replace(_esc(n), _esc(ru(n)))
    return text


GSAX60_WEAK = -0.25     # хуже — вратарь заметно пропускает лишнее (MoneyPuck)
_STATUS = {"confirmed": "подтверждён", "likely": "вероятно", "projected": "прогноз"}


def _gk(gk: Optional[Goalie], b2b: bool) -> str:
    if gk is None:
        return "неизвестен" + (" (вчера играли)" if b2b else "")
    stat = f" {gk.sv:.3f}".replace(" 0.", " .") if gk.sv is not None and gk.games else ""
    if gk.gsax is not None:
        stat += f", GSAx {gk.gsax:+.1f}"
    note = f", игр: {gk.games}" if gk.games else ""
    tail = ", вчера играли — возможен сменщик" if b2b and not gk.confirmed else (
        ", вчера играли" if b2b else "")
    return f"{_esc(gk.name)}{stat}{note} ({_STATUS.get(gk.status, gk.status)}{tail})"


def goalie_lines(v: HView) -> List[str]:
    g = v.game
    gl = v.goalies
    if not gl and not any(v.b2b):
        return ["<i>Стартовые вратари ещё не известны — в NHL это главный фактор, "
                "о котором модель не знает. Загляни ближе к матчу.</i>"]
    h, a = gl if gl else (None, None)
    out = [f"🥅 {_esc(g.home_abbr or g.home)}: {_gk(h, v.b2b[0])} · "
           f"{_esc(g.away_abbr or g.away)}: {_gk(a, v.b2b[1])}"]
    if any(x is not None and x.gsax is not None for x in (h, a)):
        out.append("<i>GSAx — голы, спасённые сверх ожидаемого по качеству бросков "
                   "(данные MoneyPuck.com)</i>")
    if not (h and a and h.confirmed and a.confirmed):
        out.append("<i>Не все вратари подтверждены — уверенность в ставке снижена; "
                   "подтверждение обычно за 1–2 часа до игры.</i>")
    return out
