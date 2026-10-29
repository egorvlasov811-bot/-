"""Мотивация и расклад сил — теория игр вокруг футбольного матча (только флаги).

Что выгодно командам, а не «кто сильнее»: сильнейшие играют вполсилы между
матчами еврокубков (ротация), уставшая команда против отдохнувшей. Линия
Pinnacle это обычно уже учитывает, поэтому шанс НЕ меняем — показываем ⚠️ в
карточке и проверке перед матчем и пишем флаг в архив (motivation_flags),
чтобы ежедневный разбор мог сравнить заход советов с флагом и без.

В НХЛ теория игр уже в модели (hockey.HockeyParams): ничьих в осн. время
больше пуассоновских (играют на очко в ОТ, tie_mult) и пустые ворота
превращают проигрыш в 1 шайбу в 2 (en_shift) — сверено с 4 тыс. матчей.

Источник — ESPN (бесплатно): дата и турнир последних матчей (lastFiveGames)
и табло еврокубков на дни после матча.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

EURO = {"uefa.champions": "Лиге чемпионов", "uefa.europa": "Лиге Европы",
        "uefa.europa.conf": "Лиге конференций"}
SHORT_REST = 3.5        # дней с прошлой игры — «короткий отдых»
REST_GAP = 2.0          # у соперника хотя бы на столько больше отдыха
EURO_AHEAD = 4          # дней вперёд — матч еврокубка
FAV = 0.45              # шанс победы, с которого команда — фаворит
SCHEMA = """
CREATE TABLE IF NOT EXISTS motivation_flags (
  home TEXT, away TEXT, day TEXT, code TEXT, side TEXT, text TEXT,
  PRIMARY KEY (home, away, day, code, side)
);
"""
_cache: Dict[tuple, tuple] = {}
TTL = 1800


def enabled() -> bool:
    return bool(os.environ.get("FOOTY_MOTIVATION", "1"))


def _dt(s: str) -> Optional[datetime]:
    try:
        t = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _last_game(last5: list, team_id: str, before: datetime) -> Optional[tuple]:
    mine = next((t for t in last5 if str((t.get("team") or {}).get("id")) == str(team_id)), None)
    best = None
    for g in (mine or {}).get("events") or []:
        t = _dt(g.get("gameDate", ""))
        if t and t < before - timedelta(hours=3) and (best is None or t > best[0]):
            best = (t, g.get("competitionName") or g.get("leagueName") or "")
    return best


def flags(d: dict, espn=None, now: Optional[datetime] = None) -> List[dict]:
    """[{code, side, text}] для футбольного матча d (home, away, kickoff, 1x2)."""
    if not enabled():
        return []
    home, away, kickoff = d.get("home", ""), d.get("away", ""), d.get("kickoff", "")
    ko = _dt(kickoff)
    if not (home and away and ko):
        return []
    key = (home, away, kickoff)
    hit = _cache.get(key)
    if hit and (now or datetime.now(timezone.utc)).timestamp() - hit[0] < TTL:
        return hit[1]
    from .coupon import team_score
    from .ru_names import ru
    if espn is None:
        from .data.espn_lineups import EspnLineups
        espn = EspnLineups()
    out: List[dict] = []
    names = {"home": ru(home), "away": ru(away)}
    p1x2 = d.get("1x2") or {}
    try:
        e = espn.find(home, away, kickoff)
    except Exception:
        e = None
    rest = {}
    if e:
        try:
            s = espn._summary(e["league"], str(e["id"]), final=False) or {}
        except Exception:
            s = {}
        for side in ("home", "away"):
            lg = _last_game(s.get("last5") or [], e[f"{side}_id"], ko)
            if lg:
                rest[side] = ((ko - lg[0]).total_seconds() / 86400, lg[1])
    for side, opp in (("home", "away"), ("away", "home")):
        if side not in rest:
            continue
        r, comp = rest[side]
        ro = rest.get(opp, (None, ""))[0]
        if r <= SHORT_REST and (ro is None or ro - r >= REST_GAP):
            txt = (f"{names[side]} играли {r:.0f} дн. назад ({comp})"
                   + (f", соперник отдыхал {ro:.0f} дн." if ro is not None else "")
                   + " — усталость, во втором тайме может «сесть»")
            out.append({"code": "short_rest", "side": side, "text": txt})
    euro = {}
    for side in ("home", "away"):
        team = home if side == "home" else away
        tid = str(e[f"{side}_id"]) if e else None
        for dd in range(1, EURO_AHEAD + 1):
            day = (ko + timedelta(days=dd)).date().isoformat()
            for lg, nm in EURO.items():
                try:
                    evs = espn._day(lg, day)
                except Exception:
                    evs = []
                for ev in evs:
                    if tid:     # ID ESPN общий для лиги и еврокубков — без путаницы «Реал/Атлетико»
                        mine = tid in (str(ev.get("home_id")), str(ev.get("away_id")))
                        is_home = tid == str(ev.get("home_id"))
                    else:
                        sh, sa = team_score(team, ev["home"]), team_score(team, ev["away"])
                        mine, is_home = max(sh, sa) >= 0.95, sh >= sa
                    if mine:
                        euro[side] = (dd, nm, ev["away"] if is_home else ev["home"])
                        break
                if side in euro:
                    break
            if side in euro:
                break
    for side, opp in (("home", "away"), ("away", "home")):
        if side not in euro:
            continue
        fav = (p1x2.get(side) or 0) >= FAV
        if opp in euro and not fav:
            continue        # еврокубок у обеих — расклад симметричный, не шумим
        dd, nm, rival = euro[side]
        txt = (f"{names[side]} через {dd} дн. играют в {nm} ({ru(rival)}) — "
               + ("фаворит может беречь основу: ставки на их победу и голы рискованнее"
                  if fav else "возможна ротация"))
        out.append({"code": "euro_next", "side": side, "text": txt})
    if e:
        try:
            out += _leg_flags(espn, e, ko, names)
        except Exception as ex:
            print(f"motivation legs: {ex}")
        try:
            out += _table_flags(espn, e, names)
        except Exception as ex:
            print(f"motivation table: {ex}")
    _cache[key] = ((now or datetime.now(timezone.utc)).timestamp(), out)
    return out


def lines(fl: List[dict]) -> List[str]:
    from . import style as st
    if not fl:
        return []
    return ["🧠 <b>Мотивация и расклад</b> <i>(линия это часто уже учла — шанс не меняю)</i>"] + \
        [f"⚠️ {st.esc(f['text'])}" for f in fl]


def record(db, d: dict, fl: List[dict]) -> None:
    if not fl:
        return
    db.executescript(SCHEMA)
    for f in fl:
        db.execute("INSERT OR IGNORE INTO motivation_flags VALUES (?,?,?,?,?,?)",
                   (d["home"], d["away"], d.get("kickoff", "")[:10], f["code"], f["side"], f["text"]))
    db.commit()


# ------------------------------------------------------------------ две встречи
LEG_BACK = range(5, 10)          # первая игра — за 5–9 дней до ответной


def _leg_flags(espn, e: dict, ko: datetime, names: dict) -> List[dict]:
    """Плей-офф в две встречи: первая игра — осторожнее (меньше голов), во второй
    ведущий по сумме обороняется, догоняющий рискует (голы в конце, фора)."""
    me = next((x for x in espn._day(e["league"], ko.date().isoformat())
               if str(x.get("id")) == str(e["id"])), None)
    leg = (me or {}).get("leg")
    if leg == 1:
        return [{"code": "leg1", "side": "", "text":
                 "первая игра из двух — обычно осторожнее: меньше голов, ничья чаще; "
                 "ТБ и победа фаворита рискованнее"}]
    if leg != 2:
        return []
    first = None
    for dd in LEG_BACK:
        for x in espn._day(e["league"], (ko - timedelta(days=dd)).date().isoformat()):
            if {str(x.get("home_id")), str(x.get("away_id"))} == {str(e["home_id"]), str(e["away_id"])} \
                    and x.get("final"):
                first = x
                break
        if first:
            break
    if not first:
        return [{"code": "leg2", "side": "", "text": "ответная игра — счёт первой не нашёл, "
                 "проверь сумму двух встреч"}]
    try:
        hs, as_ = int(first["hs"]), int(first["as"])
    except (TypeError, ValueError):
        return []
    # сумма для хозяев ответной: в первой они были гостями
    me_first_home = str(first["home_id"]) == str(e["home_id"])
    agg = (hs - as_) if me_first_home else (as_ - hs)
    if agg == 0:
        txt = f"ответная игра, по сумме ничья ({hs}:{as_}) — обеим нужно забивать"
        return [{"code": "leg2_level", "side": "", "text": txt}]
    lead, trail = ("home", "away") if agg > 0 else ("away", "home")
    gap = abs(agg)
    txt = (f"ответная игра: {names[lead]} ведут по сумме +{gap} (первая {hs}:{as_}) — "
           + ("будут обороняться, " if gap <= 2 else "вопрос почти решён, возможна ротация у лидера, ")
           + f"{names[trail]} пойдут вперёд — голы в концовке и контратаки; "
           "линия это обычно учитывает, сверь составы")
    return [{"code": "leg2_lead" if gap <= 2 else "leg2_decided", "side": lead, "text": txt}]


# ------------------------------------------------------------------ таблица
ESPN_STANDINGS = "https://site.api.espn.com/apis/v2/sports/soccer/{}/standings"
TABLE_LEFT = 6           # туров до конца — с этого момента смотрим мотивацию
EURO_ZONE, RELEG_ZONE = 6, 3


def _standings(espn, lg: str) -> List[dict]:
    def fetch():
        d = espn.get(ESPN_STANDINGS.format(lg), {})
        rows = []
        for ch in d.get("children") or [d]:
            for en in ((ch.get("standings") or {}).get("entries") or []):
                st = {x.get("name"): x.get("value") for x in en.get("stats") or []}
                rows.append({"id": str((en.get("team") or {}).get("id")),
                             "pts": st.get("points"), "gp": st.get("gamesPlayed"),
                             "rank": st.get("rank")})
        return rows
    return espn._cached(f"table_{lg}.json", 6 * 3600, fetch) or []


def _table_flags(espn, e: dict, names: dict) -> List[dict]:
    """Конец сезона: кому матч ничего не даёт (и вверх не дотянуться, и вниз не упасть)
    и кто бьётся за выживание. Только лиги (не кубки), за TABLE_LEFT туров до конца."""
    if e["league"].startswith(("uefa.", "conmebol.")):
        return []
    rows = [r for r in _standings(espn, e["league"]) if r["pts"] is not None and r["gp"]]
    n = len(rows)
    if n < 10:
        return []
    total = 2 * (n - 1)
    rows.sort(key=lambda r: -r["pts"])
    out = []
    for side in ("home", "away"):
        me = next((r for r in rows if r["id"] == str(e[f"{side}_id"])), None)
        if not me:
            continue
        left = total - int(me["gp"])
        if left > TABLE_LEFT or left <= 0:
            continue
        cap = 3 * left
        up = rows[EURO_ZONE - 1]["pts"]          # последнее еврокубковое место
        down = rows[n - RELEG_ZONE]["pts"]       # первое место вылета
        pos = rows.index(me) + 1
        if pos > EURO_ZONE and me["pts"] + cap < up and me["pts"] - down > cap:
            out.append({"code": "nothing_to_play", "side": side, "text":
                        f"{names[side]}: до конца {left} туров, ни еврокубков, ни вылета — "
                        "играть не за что, мотивация ниже"})
        elif pos >= n - RELEG_ZONE - 1 and me["pts"] - down <= 3:
            out.append({"code": "survival", "side": side, "text":
                        f"{names[side]} бьются за выживание (до конца {left} туров) — "
                        "мотивация максимальная"})
    return out
