"""Предварительные ставки: ноги модели ≥68% после фикс-снимка 21:00 МСК.

Источник вероятности — модель сервисов (hockey_service/basketball_service),
сохранённая в снимках журнала: nhl_picks.model / nba_picks.model (запись при
snapshot-all/journal run). Периодные ноги NHL дополнительно оцениваются
rolling-слоем (rolling_form.leg_estimate) по extra_lines; периодные ноги
NBA/футбола — по честной линии Shin из extra_lines (source='market', без
де-байаса, только p≥68% и EV≥+8% без overconfidence; у футбола RU-цен половин нет → ног пока
нет, справка без EV — в itb-reference). Только чтение БД —
0 запросов к API (ни платных, ни бесплатных): дашборд/бот не дёргают сеть.

Порог 0.68 — ДО де-байаса верхнего бакета (≥80% → −3 п.п.); в карточке
показывается «сырая → скорректированная», EV считается по скорректированной.
Факторы модели собираются из БД: травмы (nhl_injuries: ручные флаги +
автопарсер injury_report из ESPN, source='auto'), вратари
(g_home/g_away/g_confirmed снимка), B2B (расписание снимков). OUT/IR-звезда
даёт пометку «⛔ травма звезды — не для банка», GDT/day-to-day-звезда —
«⚠️ звезда под вопросом»; в p/EV авто-травмы не входят (shadow до CLV). PDO, броски и
GSAx — shadow-строки nhl_team_form (team_form.fill при снимке): отображение,
не расчёт, до валидации CLV. Перелёты и судьи не собираются — «нет данных».

CLI: python -m footy preliminary [--sport nhl|nba] [--min-prob 0.68]
     [--hours-before 2]  # за 1–2 часа до матча — повторное обновление
Авто-рассылка: maybe_notify() после снимков (фикс 21:00 МСК / динамик при
матчах через 1–2 ч), дедуп по (день, режим) в preliminary_sent.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MIN_PROB = 0.68
BOT_MIN_EV = 0.08            # отбор валуев: EV ≥ +8% (после де-байаса; 18.12: было +5%)
PDO_HOT, PDO_COLD = 1.05, 0.95   # границы перегретости PDO last10 (бейдж, не расчёт)
OVERCONF_P = 0.75            # модель уверена >75%…
OVERCONF_IMPLIED = 0.70      # …а рынок даёт <70% (1/кэф) → overconfidence


def _form_trend(season, l10, l5) -> str:
    """«сезон → L10 → L5» одной строкой (как внешняя модель); отсутствующие
    части пропускаются, совсем нет данных → «—/—/—»."""
    vals = [season, l10, l5]
    if all(v is None for v in vals):
        return "—/—/—"
    return " → ".join(f"{v:.1%}" for v in vals if v is not None)


def parse_home_away(bet: str, home_team: str, away_team: str) -> tuple:
    """(is_team_total, team_side) по тексту ставки: ИТБ/ИТМ — инд. тотал;
    сторона — по имени команды в тексте (или футбольной нотации ИТБ1/ИТБ2),
    иначе 'match'. Shadow-признак: только отображение/аналитика, НЕ гейт."""
    t = bet or ""
    if "ИТБ" not in t and "ИТМ" not in t:
        return False, "match"
    if home_team and home_team in t:
        return True, "home"
    if away_team and away_team in t:
        return True, "away"
    if "ИТБ1" in t or "ИТМ1" in t:
        return True, "home"
    if "ИТБ2" in t or "ИТМ2" in t:
        return True, "away"
    return True, "match"


def _overconfident(p_adj: float, price) -> bool:
    """Модель p>75% при implied рынка <70%: расхождение слишком велико,
    чтобы верить модели — нога не валуй (is_value=False).
    price — строго цена Пари (src='ru'/prices.pari): best занижает implied.
    price=None → fail-open (нет данных о рынке, фильтр не срабатывает)."""
    return bool(price) and p_adj > OVERCONF_P and 1.0 / price < OVERCONF_IMPLIED
MSK = timezone(timedelta(hours=3))
FIXED_HOUR_MSK = 21
PREMATCH_LO_H, PREMATCH_HI_H = 1.0, 2.0
SPORTS = {"nhl": ("nhl_snapshots", "nhl_lines", "nhl_picks"),
          "nba": ("nba_snapshots", "nba_lines", "nba_picks")}

SCHEMA = """
CREATE TABLE IF NOT EXISTS preliminary_sent (
  day TEXT, mode TEXT, sent_at TEXT,
  PRIMARY KEY (day, mode)
);
"""


def connect(db_path: Optional[str] = None):
    from . import journal
    db = journal.connect(db_path or journal.DEFAULT_DB)
    db.executescript(SCHEMA)
    return db


def _dt(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _after_fixed(ts: str, now: datetime) -> bool:
    """Снимок после сегодняшнего фикс-снимка 21:00 МСК."""
    t = _dt(ts).astimezone(MSK)
    n = now.astimezone(MSK)
    return t.date() == n.date() and t.hour >= FIXED_HOUR_MSK


def _latest_games(db, s_t: str, now: datetime) -> List[dict]:
    iso = now.isoformat()
    try:
        return [dict(r) for r in db.execute(
            f"SELECT * FROM {s_t} WHERE id IN (SELECT MAX(id) FROM {s_t} "
            f"GROUP BY game_id) AND start > ? ORDER BY start", (iso,))]
    except sqlite3.OperationalError:
        return []


def _football_games(db, now: datetime) -> List[dict]:
    """Футбольные снимки (таблица snapshots, kickoff) в формате snap."""
    try:
        rows = db.execute(
            "SELECT * FROM snapshots WHERE id IN (SELECT MAX(id) FROM snapshots "
            "GROUP BY fixture_id) AND kickoff > ? ORDER BY kickoff",
            (now.isoformat(),)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{"id": r["id"], "game_id": r["fixture_id"], "home": r["home"],
             "away": r["away"], "start": r["kickoff"], "taken_at": r["taken_at"]}
            for r in rows]


def _injuries(db, team: str) -> List[dict]:
    try:
        rows = db.execute("SELECT player, status, is_star FROM nhl_injuries "
                          "WHERE team=? AND status IN ('out','ir','gdt','dtd')",
                          (team,)).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for r in rows:
        star = bool(r["is_star"])
        if not star:
            ts = db.execute("SELECT player FROM nhl_top_scorers WHERE team=?",
                            (team,)).fetchone()
            star = bool(ts and ts["player"] and
                        ts["player"].lower() == r["player"].lower())
        out.append({"player": r["player"], "status": r["status"], "star": star})
    return out


def _b2b(db, s_t: str, team: str, start: str) -> bool:
    try:
        prev = (_dt(start).date() - timedelta(days=1)).isoformat()
        return db.execute(f"SELECT 1 FROM {s_t} WHERE (home=? OR away=?) "
                          f"AND substr(start,1,10)=? LIMIT 1",
                          (team, team, prev)).fetchone() is not None
    except (sqlite3.OperationalError, ValueError):
        return False


def _goalies(db, snap: dict) -> Optional[dict]:
    if not snap.get("g_home") and not snap.get("g_away"):
        return None
    conf = bool(snap.get("g_confirmed"))
    return {"home": {"name": snap.get("g_home"), "confirmed": conf},
            "away": {"name": snap.get("g_away"), "confirmed": conf}}


def _abbr(team: str) -> str:
    from .data.nhl import NHL_TEAMS
    for ab, name in NHL_TEAMS.items():
        if name == team:
            return ab
    return team


FACT_TRAVEL_BADGE_KM = 500   # плашка travel (отображение); гейт отбора — 1000


def fact_flags(db, home: str, away: str, now: Optional[datetime] = None,
               sport: str = "nhl"):
    """Плашки fact-check у ноги (спека 22.12, только отображение): флаги обеих
    команд с аббревиатурой + цвет 🟢/🟡/🔴 — 🔴 при 2+ флагах или B2B+travel>1000.
    NBA: b2b/streak (travel и goalie у NBA нет). Не гейт: EV/prob/отбор не
    зависят от плашек."""
    from . import team_form
    now = now or datetime.now(timezone.utc)
    nba = (sport or "").lower() in ("basketball", "nba")
    flags, hot = [], False
    for team in (home, away):
        try:
            f = (team_form.latest_nba(db, team, now) if nba
                 else team_form.latest(db, team, now))
        except Exception:
            f = None
        if not f:
            continue
        ab = _abbr(team)
        b2b = (f.get("b2b_flag") or 0) == 1
        km = f.get("travel_km") or 0.0
        if b2b:
            flags.append(f"B2B {ab}")
        if km > FACT_TRAVEL_BADGE_KM:
            flags.append(f"travel:{km:.0f}км {ab}")
        if (f.get("losing_streak") or 0) >= 3:
            flags.append(f"streak:{f['losing_streak']} {ab}")
        if not nba:
            gs = f.get("goalie_status") or "unknown"
            if gs != "confirmed":
                flags.append(f"goalie:{gs} {ab}")
        if b2b and km > 1000:
            hot = True
    color = "🔴" if (hot or len(flags) >= 2) else ("🟡" if flags else "🟢")
    return flags, color


def _form_side(row: Optional[dict], team: str, mapping: dict) -> Optional[dict]:
    """mapping: ключ карточки -> колонка nhl_team_form; нет значения — None."""
    if row is None or row.get(next(iter(mapping.values()))) is None:
        return None
    return {"team": _abbr(team), **{k: row.get(c) for k, c in mapping.items()}}


def _inj_gate(lst: List[dict]) -> Optional[dict]:
    """OUT/IR звезда → ⛔ гейт-пометка; GDT/day-to-day звезда → вопрос.
    shadow: до валидации CLV — только пометка и UI, не p/EV."""
    for i in lst:
        if i["star"] and i["status"] in ("out", "ir"):
            return {"kind": "out", "player": i["player"]}
    for i in lst:
        if i["star"] and i["status"] in ("gdt", "dtd"):
            return {"kind": "gdt", "player": i["player"]}
    return None


def _features(db, sport: str, s_t: str, snap: dict, now: datetime) -> dict:
    home, away, start = snap["home"], snap["away"], snap["start"]
    inj_h = _injuries(db, home) if sport == "nhl" else []
    inj_a = _injuries(db, away) if sport == "nhl" else []
    gate_h, gate_a = _inj_gate(inj_h), _inj_gate(inj_a)
    # shadow-фичи: отображение, не расчёт, до валидации CLV (nhl_team_form)
    from . import team_form
    fh = team_form.latest(db, home, now) if sport == "nhl" else None
    fa = team_form.latest(db, away, now) if sport == "nhl" else None

    def pair(mapping):
        h, a = _form_side(fh, home, mapping), _form_side(fa, away, mapping)
        return {"home": h, "away": a} if (h or a) else None

    def overheat(f):
        v = (f or {}).get("last10_pdo")
        return bool(v is not None and (v > PDO_HOT or v < PDO_COLD))

    gd_h = (fh or {}).get("goalie_disagree")
    gd_a = (fa or {}).get("goalie_disagree")
    from . import vbank

    def fatigue(f):
        if not f:
            return None
        km = f.get("travel_km")
        if vbank.is_fatigued(f.get("b2b_flag"), km):
            return ("B2B+travel %.0fкм" if (f.get("b2b_flag") or 0) == 1
                    else "travel %.0fкм") % km
        return None

    fat_h, fat_a = fatigue(fh), fatigue(fa)
    return {
        "injuries": {"home": inj_h, "away": inj_a},
        "injury_gate": {"home": gate_h, "away": gate_a} if (gate_h or gate_a) else None,
        "goalies": _goalies(db, snap) if sport == "nhl" else None,
        "gsax": pair({"gsax60": "gsax60", "goalie": "goalie"}),
        "goalie_disagree": {"home": gd_h, "away": gd_a} if (gd_h or gd_a) else None,
        "b2b": {"home": _b2b(db, s_t, home, start),
                "away": _b2b(db, s_t, away, start)},
        "pdo": pair({"season": "pdo", "last10": "last10_pdo"}),
        # pdo_overheated — display-only shadow-фича. НИКОГДА не использовать
        # в условиях отбора/гейтах (is_value/overconfidence/continue). Решение
        # о ставке — за человеком. См. README «shadow-фичи».
        "pdo_overheated": {"home": overheat(fh), "away": overheat(fa)},
        "pdo_last10": {"home": (fh or {}).get("last10_pdo"),
                       "away": (fa or {}).get("last10_pdo")},
        # ot_rate — display-only shadow (доля OT/SO за сезон из nhl_results);
        # в EV/prob/гейты не входит, как и PDO
        "ot_rate": {"home": (fh or {}).get("ot_rate"),
                    "away": (fa or {}).get("ot_rate")},
        "shots": pair({"season": "shots_for", "last5": "last5_shots"}),
        "travel": pair({"km": "travel_km"}),
        # форма L10/L5, усталость и стоп-команды — shadow (19.12): только
        # отображение, в EV/prob/гейты не входят
        "win_rate": pair({"l10": "win_rate_l10", "l5": "win_rate_l5"}),
        "fatigue": {"home": fat_h, "away": fat_a} if (fat_h or fat_a) else None,
        "losing_streak": {"home": (fh or {}).get("losing_streak"),
                          "away": (fa or {}).get("losing_streak")},
        "is_stopping_team": {
            "home": vbank.is_stopping_team((fh or {}).get("losing_streak")),
            "away": vbank.is_stopping_team((fa or {}).get("losing_streak"))},
        "referees": None,      # судьи: нет разрешённого источника, отложено
    }


def _extra_label(leg: dict, home: str, away: str) -> Optional[str]:
    from . import rolling_form
    parsed = rolling_form._parse_leg(leg, home, away)
    if parsed is None:
        return None
    kind, period, team, ou, point = parsed
    if kind == "itb":
        return (f"{'ИТБ' if ou == 'over' else 'ИТМ'} {team} {point:g} "
                f"в {period}-м периоде")
    if kind == "sp":
        return f"Фора {team} {point:+g} в {period}-м периоде"
    return (f"{'ТБ' if ou == 'over' else 'ТМ'} {point:g} в {period}-м периоде")


def collect_picks(db, sport: Optional[str] = None, min_prob: float = MIN_PROB,
                  hours_before: Optional[float] = None,
                  now: Optional[datetime] = None,
                  value_only: bool = False) -> List[dict]:
    """Ноги модели ≥ min_prob (до де-байаса) по последним снимкам будущих
    матчей. hours_before=2 — только матчи со стартом через 1–2 часа.
    is_value = EV ≥ +8% (после де-байаса) И не overconfidence (модель >75%
    при рынке <70%): вероятная нога без EV — не сигнал к ставке;
    value_only=True оставляет только валуи."""
    from . import value_bets as vb, vbank, team_form
    from .value import apply_ot_correction
    seasons: dict = {}
    now = now or datetime.now(timezone.utc)
    sports = {k: v for k, v in SPORTS.items()
              if sport is None or k == sport.lower()}
    out: List[dict] = []
    for sp, (s_t, l_t, p_t) in sports.items():
        for snap in _latest_games(db, s_t, now):
            start = _dt(snap["start"])
            if hours_before is not None:
                lo = now + timedelta(hours=hours_before - 1)
                hi = now + timedelta(hours=hours_before)
                if not (lo <= start <= hi):
                    continue
            feats = _features(db, sp, s_t, snap, now)
            base = {"sport": sp, "game_id": snap["game_id"],
                    "home": snap["home"], "away": snap["away"],
                    "start": snap["start"],
                    "after_fixed": _after_fixed(snap["taken_at"], now),
                    "taken_at": snap["taken_at"], "features": feats}
            try:
                rows = db.execute(
                    f"SELECT p.label, p.market, p.side, p.point, p.model, "
                    f"p.price, l.fair, l.best, l.ru FROM {p_t} p "
                    f"LEFT JOIN {l_t} l ON l.snapshot_id = p.snapshot_id "
                    f"AND l.game_id = p.game_id AND l.market = p.market "
                    f"AND l.side = p.side AND l.point = p.point "
                    f"WHERE p.snapshot_id = ? AND p.model IS NOT NULL "
                    f"AND p.model >= ?", (snap["id"], min_prob)).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for r in rows:
                # EV/implied — строго по цене Пари (lines.ru); best/price
                # советника могли быть зарубежными и завышали EV
                price = r["ru"]
                if not price:
                    continue
                p_raw = r["model"]
                ot = feats["ot_rate"]
                p_raw, ot_factor = apply_ot_correction(
                    p_raw, ot["home"], ot["away"], r["market"], r["side"], r["point"])
                p_adj = vb.debias(p_raw)
                ev = p_adj * price - 1
                tt, tside = parse_home_away(r["label"], base["home"], base["away"])
                out.append({**base, "label": r["label"], "market": r["market"],
                            "side": r["side"], "point": r["point"],
                            "prob": p_raw, "prob_adj": p_adj, "price": price,
                            "best_price": r["best"],
                            "is_team_total": tt, "team_side": tside,
                            "fair": r["fair"], "ev": ev,
                            "is_value": ev >= BOT_MIN_EV
                            and not _overconfident(p_adj, price),
                            "ot_correction_applied": ot_factor < 1.0,
                            "ot_correction_factor": ot_factor,
                            "source": "journal"})
            if sp == "nhl":
                out += _rolling_legs(db, snap, min_prob, vb, base, now)
            elif sp == "nba":
                out += _market_period_legs(db, snap, min_prob, base, now)
    if sport is None or sport.lower() == "football":
        for snap in _football_games(db, now):
            start = _dt(snap["start"])
            if hours_before is not None:
                lo = now + timedelta(hours=hours_before - 1)
                hi = now + timedelta(hours=hours_before)
                if not (lo <= start <= hi):
                    continue
            base = {"sport": "football", "game_id": snap["game_id"],
                    "home": snap["home"], "away": snap["away"],
                    "start": snap["start"],
                    "after_fixed": _after_fixed(snap["taken_at"], now),
                    "taken_at": snap["taken_at"],
                    "features": _features(db, "football", "snapshots", snap, now)}
            out += _market_period_legs(db, snap, min_prob, base, now, "football")
    from . import settle_loop, period_stops
    pats = {(g["market"], g["side"]): g
            for g in settle_loop.working_patterns(db, now=now)}
    for p in out:
        p["pdo_overheated"] = p["features"]["pdo_overheated"]
        p["ot_rate_home"] = p["features"]["ot_rate"]["home"]
        p["ot_rate_away"] = p["features"]["ot_rate"]["away"]
        # обратная связь по рабочим паттернам (7 дней): только отображение,
        # НЕ гейт — решение за человеком; EV/prob/is_value не зависят от него
        pat = pats.get((p["market"], p["side"]))
        p["pattern_winrate"] = pat["winrate"] if pat else None
        p["pattern_n"] = pat["n"] if pat else None
        # только отображение: периодные ноги остаются в справке, но не премиум
        p["is_period_market"] = vbank.is_period_market(p["market"], p["label"])
        # эмпирический стоп-фильтр периодных ног (21.12): аудит n<30 → гейт
        # выключен, только ⛔-пометка; лайв-состояния в прематче нет (None)
        p["period_stop_reason"] = period_stops.period_stop_reason(
            p, p.get("score_state"))
        p.setdefault("ot_correction_applied", False)
        p.setdefault("ot_correction_factor", 1.0)
        # команда ноги: для ИТБ/ИТМ — своя сторона, иначе хозяева (19.12)
        ts = p.get("team_side") if p.get("is_team_total") else "home"
        wr = (p["features"].get("win_rate") or {}).get(ts) or {}
        p["form_l10"] = wr.get("l10")
        p["form_l5"] = wr.get("l5")
        # ценовая роль (клей/несущая) — только отображение, не гейт (21.12)
        p["price_role"] = vbank.get_price_role(p["price"], p["ev"], p["market"])
        # сезон/L10/L5 одной строкой — только периодные ноги (спека 21.12)
        if p["is_period_market"]:
            if p["sport"] not in seasons:
                seasons[p["sport"]] = team_form.season_win_rates(db, p["sport"])
            team = p["away"] if ts == "away" else p["home"]
            p["form_trend"] = _form_trend(seasons[p["sport"]].get(team),
                                          p["form_l10"], p["form_l5"])
        else:
            p["form_trend"] = None
        reason = (p["features"].get("fatigue") or {}).get(ts)
        p["is_fatigued"] = bool(reason)
        p["fatigue_reason"] = reason
        streak = (p["features"].get("losing_streak") or {}).get(ts)
        p["losing_streak"] = streak
        p["is_stopping_team"] = vbank.is_stopping_team(streak)
        # fact-check гейты отбора (спека 22.12): только premium/strategy, NHL;
        # shadow-контур не трогается. ⛔-пометка в payload + снижение confidence
        p["fact_blocked"] = False
        p["fact_reason"] = ""
        if p["sport"] == "nhl":
            backed = (p.get("team_side") if p.get("is_team_total")
                      else (p.get("side") if p.get("side") in ("home", "away")
                            else None))
            ok, reason, conf = vbank.check_fact_filters(
                db, p["home"], p["away"], backed, now)
            p["fact_blocked"] = not ok
            p["fact_reason"] = reason
            if conf < 1.0:
                p["prob_adj"] = p["prob_adj"] * conf
                p["ev"] = p["prob_adj"] * p["price"] - 1
                p["is_value"] = (p["ev"] >= BOT_MIN_EV
                                 and not _overconfident(p["prob_adj"], p["price"]))
        # плашки fact-check у ноги (22.12, только отображение, не гейт)
        p["fact_flags"], p["fact_color"] = fact_flags(
            db, p["home"], p["away"], now, sport=p["sport"])
        p["corridor_min"], p["corridor_max"] = vbank.corridor_bounds(
            p["market"], p["side"], db)
        p["price_in_corridor"] = vbank.check_price_corridor(
            p["market"], p["side"], p["price"], db)
    # гейт стоп-фильтров только при подтверждённой эмпирике (n≥30, wr<50%);
    # аудит 21.12: n=7/n=6 → выключен, ноги остаются с ⛔-пометкой
    if period_stops.gate_enabled(period_stops.audit_period_stops(db)):
        out = [p for p in out if not p.get("period_stop_reason")]
    if value_only:
        out = [p for p in out if p["is_value"]]
    out.sort(key=lambda r: -r["ev"])
    return out


def _rolling_legs(db, snap: dict, min_prob: float, vb, base: dict,
                  now: datetime) -> List[dict]:
    """Периодные ноги NHL из extra_lines: модельная rolling-оценка (сырая)."""
    from . import rolling_form
    try:
        # game_id в extra_lines — хэш события Odds API, не числовой id снимка;
        # taken_at экстра чуть позже снимка того же прогона — стык по именам
        # и времени не позже now (как vbank._extra_legs / itb_reference)
        rows = db.execute(
            "SELECT * FROM extra_lines WHERE sport='hockey' AND home=? AND away=? "
            "AND ru IS NOT NULL AND fair IS NOT NULL AND taken_at <= ? "
            "ORDER BY taken_at DESC",
            (snap["home"], snap["away"], now.isoformat())).fetchall()
    except sqlite3.OperationalError:
        return []
    seen, out = set(), []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        leg = dict(r)
        try:
            est = rolling_form.leg_estimate(db, leg, snap["home"], snap["away"])
        except Exception:
            est = None
        if not est or est.get("adj") is None or est["adj"] < min_prob:
            continue
        label = _extra_label(leg, snap["home"], snap["away"])
        if label is None:
            continue
        p_raw = est["adj"]
        p_adj = vb.debias(p_raw)
        pari = _pari_price(r)
        if pari is None:      # нет цены Пари — нет надёжной цены для EV
            continue
        ev = p_adj * pari - 1
        tt, tside = parse_home_away(label, base["home"], base["away"])
        out.append({**base, "label": label, "market": r["market"],
                    "side": r["side"], "point": r["point"],
                    "prob": p_raw, "prob_adj": p_adj, "price": pari,
                    "best_price": r["ru"],
                    "is_team_total": tt, "team_side": tside,
                    "fair": r["fair"], "ev": ev,
                    "is_value": ev >= BOT_MIN_EV
                    and not _overconfident(p_adj, pari),
                    "source": "rolling", "rolling": est})
    return out


def _market_period_legs(db, snap: dict, min_prob: float, base: dict,
                        now: datetime, sport: str = "nba") -> List[dict]:
    """Периодные ноги NBA/футбола из extra_lines: p = честная линия Shin
    (рынок, не модель) — де-байас не применяется (калибровка построена на
    модельных p). Порог p ≥ min_prob и EV ≥ +8%: без перевеса нога не
    показывается; overconfidence (p>75% при рынке <70%) → is_value=False.
    У футбола RU-цен половин нет → ru NULL → ног нет (справка без EV живёт
    в itb-reference)."""
    from . import extra_markets as em
    sp_key = "basketball" if sport == "nba" else "football"
    try:
        rows = db.execute(
            "SELECT * FROM extra_lines WHERE sport=? AND home=? AND away=? "
            "AND ru IS NOT NULL AND fair IS NOT NULL AND taken_at <= ? "
            "ORDER BY taken_at DESC",
            (sp_key, snap["home"], snap["away"], now.isoformat())).fetchall()
    except sqlite3.OperationalError:
        return []
    seen, out = set(), []
    for r in rows:
        k = (r["market"], r["side"], r["point"])
        if k in seen:
            continue
        seen.add(k)
        p = r["fair"]
        if p < min_prob:
            continue
        pari = _pari_price(r)
        if pari is None:      # нет цены Пари — нет надёжной цены для EV
            continue
        ev = p * pari - 1
        if ev < BOT_MIN_EV:
            continue
        label = em._label(r["market"], r["side"], r["point"],
                          snap["home"], snap["away"], sport) + " (рынок)"
        tt, tside = parse_home_away(label, base["home"], base["away"])
        out.append({**base, "label": label,
                    "market": r["market"], "side": r["side"], "point": r["point"],
                    "prob": p, "prob_adj": p, "price": pari,
                    "best_price": r["ru"],
                    "is_team_total": tt, "team_side": tside,
                    "fair": r["fair"], "ev": ev,
                    "is_value": not _overconfident(p, pari),
                    "source": "market"})
    return out


def _pari_price(r) -> Optional[float]:
    """Цена Пари из extra_lines.prices (JSON {pari/fonbet/marathon}).
    Legacy-строки без prices (до 17.12) — ru как приближение; нет Пари →
    None (fail-open: overconfidence не срабатывает, нога без цены не валуй)."""
    import json
    try:
        prices = json.loads(r["prices"]) if r["prices"] else None
    except (TypeError, ValueError):
        prices = None
    if prices is None:
        return r["ru"]
    return prices.get("pari")


def _f_line(f: dict, key: str) -> str:
    v = f.get(key)
    if key == "injuries":
        parts = []
        for side in ("home", "away"):
            for i in v.get(side) or []:
                parts.append(f"{i['player']} ({i['status']}"
                             + (", звезда" if i["star"] else "") + ")")
        return ", ".join(parts) or "—"
    if key == "goalies":
        if not v:
            return "—"
        return " / ".join(
            f"{v[s]['name'] or '—'} ({'подтверждён' if v[s]['confirmed'] else 'прогноз'})"
            for s in ("home", "away"))
    if key == "b2b":
        parts = [f"{s} играл вчера" for s in ("home", "away") if v.get(s)]
        return ", ".join(parts) or "—"
    if key in ("pdo", "shots", "travel", "gsax"):
        if not v:
            return "нет данных"
        parts = []
        for s in ("home", "away"):
            d = v.get(s)
            if not d:
                continue
            t = d["team"]
            if key == "pdo":
                parts.append(f"{t}: сезон {d['season']:.3f} → последние 10 "
                             + (f"{d['last10']:.3f}" if d["last10"] is not None
                                else "нет данных"))
            elif key == "shots":
                parts.append(f"{t}: сезон {d['season']:.1f}/матч, последние 5 "
                             + (f"{d['last5']:.1f}" if d["last5"] is not None
                                else "нет данных"))
            elif key == "travel":
                parts.append(f"{t}: {d['km']:.0f} км")
            else:
                parts.append(f"{t}: {d['goalie'] or '—'} GSAx/60 {d['gsax60']:+.2f}")
        return "; ".join(parts) or "нет данных"
    return "нет данных" if v is None else str(v)


def render(picks: List[dict], min_ev: Optional[float] = None) -> str:
    # в режиме фильтра (бот/CLI) overconfidence-ноги не попадают в список
    rows = [p for p in picks if (min_ev is None or p["ev"] >= min_ev)
            and (min_ev is None or not _overconfident(p["prob_adj"], p["price"]))]
    lines = [f"🎯 Предварительные ставки (порог {MIN_PROB * 100:.0f}%):"]
    if min_ev is not None:
        lines.append("⚠️ ставим только валуи; вероятные без EV — не для банка")
    if not rows:
        lines.append("Ног с модельной вероятностью ≥ порога пока нет "
                     "(появятся после фикс-снимка 21:00 МСК и динамиков).")
        return "\n".join(lines)
    for p in rows:
        icon = {"nhl": "🏒", "nba": "🏀", "football": "⚽"}.get(p["sport"], "🏒")
        ko = _dt(p["start"]).astimezone(MSK).strftime("%d.%m %H:%M")
        prob_line = (f"Вероятность: {p['prob'] * 100:.0f}% (рынок Shin, без де-байаса)"
                     if p.get("source") == "market" else
                     f"Вероятность: {p['prob'] * 100:.0f}% → {p['prob_adj'] * 100:.0f}% "
                     f"(де-байас)")
        lines += ["", f"{icon} {p['home']} — {p['away']}, {ko} МСК",
                  p["label"],
                  f"{prob_line}"
                  + (f" · сезон/L10/L5: {p['form_trend']}"
                     if p.get("form_trend") else "")
                  + f" | EV {p['ev'] * 100:+.1f}% | кэф Пари {p['price']:.2f}"
                  + (f" {p['price_role']}" if p.get("price_role") else "")
                  + (f" {p['fact_color']} [{', '.join(p['fact_flags'])}]"
                     if p.get("fact_flags") else f" {p.get('fact_color', '')}")
                  + (f" · лучшая {p['best_price']:.2f}" if p.get("best_price") else ""),
                  (f"💎 валуй EV {p['ev'] * 100:+.1f}%" if p["is_value"] else
                   ("⚠️ overconfidence (модель >75%, рынок <70%) — не для банка"
                    if p["ev"] >= BOT_MIN_EV
                    and _overconfident(p["prob_adj"], p["price"]) else
                    "только вероятная (" + ("EV≤0" if p["ev"] <= 0 else
                                           f"EV<+{BOT_MIN_EV * 100:.0f}%")
                    + ") — не для банка"))]
        if p.get("is_team_total") and p.get("team_side") == "away":
            lines.append("🏠 гостевая ИТБ (недокалибровано)")
        if p.get("is_period_market"):
            lines.append("⏱️ периодный — не для премиума")
        if p.get("ot_correction_applied"):
            lines.append(f"⚠️ OT-коррекция: fair снижен на "
                         f"{(1 - p['ot_correction_factor']) * 100:.0f}%")
        f10, f5 = p.get("form_l10"), p.get("form_l5")
        if f10 is not None and f5 is not None and f10 != f5:
            fl = f"📊 форма L10/L5: {f10 * 100:.0f}%/{f5 * 100:.0f}%"
            if f5 > f10 + 0.1:
                fl += " 🔥 горячая форма"
            elif f5 < f10 - 0.1:
                fl += " ❄️ холодная форма"
            lines.append(fl)
        if p.get("price_in_corridor") is False and p.get("corridor_min") is not None:
            from . import labels
            lines.append(f"⚠️ цена вне коридора ({p['corridor_min']:.2f}-"
                         f"{p['corridor_max']:.2f} для {labels.market_ru(p['market'])})")
        if p.get("is_fatigued"):
            lines.append(f"😴 усталость: {p['fatigue_reason']}")
        if p.get("is_stopping_team"):
            word = "поражения" if 2 <= p["losing_streak"] <= 4 else "поражений"
            lines.append(f"🛑 стоп-команда ({p['losing_streak']} {word} подряд)")
        if p.get("fact_blocked"):
            lines.append(f"⛔ fact-filter: {p['fact_reason']}")
        oh, oa = p.get("ot_rate_home"), p.get("ot_rate_away")
        if oh is not None or oa is not None:
            fh_ = f"{oh * 100:.0f}%" if oh is not None else "—"
            fa_ = f"{oa * 100:.0f}%" if oa is not None else "—"
            lines.append(f"⏱️ OT rate: home {fh_}, away {fa_}"
                         + (" ⚠️ высокая доля OT"
                            if (oh or 0) > 0.25 or (oa or 0) > 0.25 else ""))
        if (p.get("pattern_winrate") or 0) >= 0.60:
            lines.append(f"📊 паттерн winrate: {p['pattern_winrate'] * 100:.0f}% "
                         f"({p['pattern_n']} ног)")
        if p.get("period_stop_reason"):
            lines.append(f"⛔ стоп-фильтр: {p['period_stop_reason']}")
        for side, team in (("home", p["home"]), ("away", p["away"])):
            if (p.get("pdo_overheated") or {}).get(side):
                v = (p["features"].get("pdo_last10") or {}).get(side)
                lines.append(f"⚠️ PDO перегрет у {team}: last10={v:.3f}"
                             if v is not None else f"⚠️ PDO перегрет у {team}")
        lines += ["Факторы:"]
        f = p["features"]
        lines.append(f"🏥 Травмы: {_f_line(f, 'injuries')}")
        ig = f.get("injury_gate") or {}
        for side, team in (("home", p["home"]), ("away", p["away"])):
            g = ig.get(side)
            if not g:
                continue
            if g["kind"] == "out":
                lines.append(f"⛔ травма звезды — не для банка "
                             f"({_abbr(team)}: {g['player']})")
            else:
                lines.append(f"⚠️ звезда под вопросом ({_abbr(team)}: {g['player']})")
        lines.append(f"🥅 Вратари: {_f_line(f, 'goalies')}")
        lines.append(f"📈 GSAx: {_f_line(f, 'gsax')}")
        gd = f.get("goalie_disagree") or {}
        for side, team in (("home", p["home"]), ("away", p["away"])):
            if gd.get(side):
                txt = gd[side]
                icon = "⚠️" if txt.startswith("⚠️") else "⏳"
                lines.append(f"{icon} {_abbr(team)}: {txt.removeprefix('⚠️ ')}")
        lines.append(f"🔄 B2B: {_f_line(f, 'b2b')}")
        lines.append(f"📊 PDO: {_f_line(f, 'pdo')}")
        lines.append(f"🏒 Броски: {_f_line(f, 'shots')}")
        lines.append(f"✈️ Перелёты: {_f_line(f, 'travel')}")
        lines.append(f"⚖️ Судьи: {_f_line(f, 'referees')}")
    from . import vbank
    lines += ["", f"💎 Премиум-контур: ноги ≥{vbank.PREMIUM_MIN_P * 100:.0f}% и кэф "
              f"≥ {vbank.PREMIUM_MIN_ODDS:.2f} по цене не ниже честной (окно T-60…T-10); "
              "обычные ноги выше — без фильтра кэфа."]
    lines += ["", "Предварительно — не автоставка; сверка за 1–2 ч до матча."]
    return "\n".join(lines)


def _mode(db, now: datetime) -> Optional[str]:
    n = now.astimezone(MSK)
    if n.hour == FIXED_HOUR_MSK:
        return "fixed"
    for s_t, _, _ in SPORTS.values():
        for g in _latest_games(db, s_t, now):
            h = (_dt(g["start"]) - now).total_seconds() / 3600
            if PREMATCH_LO_H <= h <= PREMATCH_HI_H:
                return "prematch"
    return None


def notify(db_path: Optional[str] = None, now: Optional[datetime] = None,
           send=None, recipients=None) -> int:
    """Авто-рассылка после снимков: режим fixed (21:00 МСК) или prematch
    (матчи через 1–2 ч). Дедуп по (день, режим). Возвращает число отправлений."""
    now = now or datetime.now(timezone.utc)
    db = connect(db_path)
    mode = _mode(db, now)
    if mode is None:
        return 0
    day = now.astimezone(MSK).date().isoformat()
    cur = db.execute("INSERT OR IGNORE INTO preliminary_sent (day, mode, sent_at) "
                     "VALUES (?,?,?)", (day, mode, now.isoformat(timespec="seconds")))
    db.commit()
    if cur.rowcount == 0:
        return 0
    picks = collect_picks(db, now=now)
    text = render(picks, min_ev=BOT_MIN_EV)
    ids = recipients if recipients is not None else [
        int(x) for x in os.environ.get("TELEGRAM_ALLOWED_IDS", "")
        .replace(" ", "").split(",") if x]
    if send is None:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if token and ids:
            from .tgbot import _http_api
            api = _http_api(token)

            def send(chat, txt):
                api("sendMessage", {"chat_id": chat, "text": txt,
                                    "disable_web_page_preview": True})
        else:
            send = None
    sent = 0
    if send is not None:
        for chat in ids:
            try:
                send(chat, text)
                sent += 1
            except Exception as e:
                print(f"preliminary send {chat}: {type(e).__name__}: {e}")
    else:
        print(f"preliminary ({mode}, нет отправителя):\n{text}")
    return sent


def maybe_notify(db_path: Optional[str] = None,
                 now: Optional[datetime] = None) -> int:
    """Хук после успешного снимка (фикс/динамик/ручной snapshot-all).
    Сбой рассылки не ломает прогон снимка."""
    try:
        return notify(db_path, now=now)
    except Exception as e:
        print(f"preliminary notify: {type(e).__name__}: {e}")
        return 0
