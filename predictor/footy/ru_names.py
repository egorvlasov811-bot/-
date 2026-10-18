"""Русские названия клубов для карточек ставок («Гавр - Осер»).

Ключи — английские названия (как у football-data.org / The Odds API без
FC/CF); сопоставление нечёткое (teams.best_match). Неизвестный клуб —
английское имя без служебных слов.
"""

from __future__ import annotations

from functools import lru_cache

from . import teams as tm

RU = {
    # Англия
    "Arsenal": "Арсенал", "Aston Villa": "Астон Вилла", "Bournemouth": "Борнмут",
    "Brentford": "Брентфорд", "Brighton & Hove Albion": "Брайтон", "Chelsea": "Челси",
    "Coventry City": "Ковентри", "Crystal Palace": "Кристал Пэлас", "Everton": "Эвертон",
    "Fulham": "Фулхэм", "Hull City": "Халл Сити", "Ipswich Town": "Ипсвич",
    "Leeds United": "Лидс", "Liverpool": "Ливерпуль", "Manchester City": "Манчестер Сити",
    "Manchester United": "Манчестер Юнайтед", "Newcastle United": "Ньюкасл",
    "Nottingham Forest": "Ноттингем Форест", "Sunderland": "Сандерленд",
    "Tottenham Hotspur": "Тоттенхэм", "West Ham United": "Вест Хэм",
    "Wolverhampton Wanderers": "Вулверхэмптон", "Burnley": "Бёрнли",
    "Southampton": "Саутгемптон", "Leicester City": "Лестер", "Middlesbrough": "Мидлсбро",
    "Norwich City": "Норвич", "Watford": "Уотфорд", "West Bromwich Albion": "Вест Бромвич",
    "Sheffield United": "Шеффилд Юнайтед", "Stoke City": "Сток Сити",
    "Swansea City": "Суонси", "Cardiff City": "Кардифф", "Birmingham City": "Бирмингем",
    "Blackburn Rovers": "Блэкберн", "Bristol City": "Бристоль Сити", "Derby County": "Дерби",
    "Millwall": "Миллуолл", "Portsmouth": "Портсмут", "Preston North End": "Престон",
    "Queens Park Rangers": "КПР", "Wrexham": "Рексем", "Charlton Athletic": "Чарльтон",
    "Bolton Wanderers": "Болтон", "Lincoln City": "Линкольн",
    # Испания
    "Alaves": "Алавес", "Athletic Club": "Атлетик", "Atletico Madrid": "Атлетико",
    "Barcelona": "Барселона", "Real Betis": "Бетис", "Celta Vigo": "Сельта", "Elche": "Эльче",
    "Espanyol": "Эспаньол", "Getafe": "Хетафе", "Deportivo La Coruna": "Депортиво",
    "Levante": "Леванте", "Malaga": "Малага", "Osasuna": "Осасуна",
    "Real Madrid": "Реал Мадрид", "Racing Santander": "Расинг", "Sevilla": "Севилья",
    "Real Sociedad": "Реал Сосьедад", "Valencia": "Валенсия", "Rayo Vallecano": "Райо Вальекано",
    "Villarreal": "Вильярреал", "Girona": "Жирона", "Mallorca": "Мальорка",
    "Real Oviedo": "Овьедо",
    # Германия
    "Augsburg": "Аугсбург", "Bayern Munchen": "Бавария", "Borussia Dortmund": "Боруссия Д",
    "Eintracht Frankfurt": "Айнтрахт Ф", "Elversberg": "Эльферсберг", "Koln": "Кёльн",
    "Freiburg": "Фрайбург", "Hamburger SV": "Гамбург", "Hoffenheim": "Хоффенхайм",
    "Bayer Leverkusen": "Байер", "Borussia Monchengladbach": "Боруссия М",
    "Mainz": "Майнц", "Paderborn": "Падерборн", "RB Leipzig": "Лейпциг",
    "Schalke": "Шальке", "Stuttgart": "Штутгарт", "Union Berlin": "Унион Берлин",
    "Werder Bremen": "Вердер", "Wolfsburg": "Вольфсбург", "St Pauli": "Санкт-Паули",
    "Heidenheim": "Хайденхайм",
    # Италия
    "Atalanta": "Аталанта", "Bologna": "Болонья", "Cagliari": "Кальяри", "Como": "Комо",
    "Fiorentina": "Фиорентина", "Frosinone": "Фрозиноне", "Genoa": "Дженоа",
    "Internazionale": "Интер", "Juventus": "Ювентус", "Lazio": "Лацио", "Lecce": "Лечче",
    "Milan": "Милан", "Monza": "Монца", "Napoli": "Наполи", "Parma": "Парма", "Roma": "Рома",
    "Sassuolo": "Сассуоло", "Torino": "Торино", "Udinese": "Удинезе", "Venezia": "Венеция",
    "Verona": "Верона", "Pisa": "Пиза", "Cremonese": "Кремонезе", "Empoli": "Эмполи",
    # Франция
    "Angers": "Анже", "Auxerre": "Осер", "Brest": "Брест", "Le Havre": "Гавр",
    "Le Mans": "Ле-Ман", "Lens": "Ланс", "Lille": "Лилль", "Lorient": "Лорьян",
    "Olympique Lyonnais": "Лион", "Olympique de Marseille": "Марсель", "Monaco": "Монако",
    "Nice": "Ницца", "Paris FC": "Париж", "Paris Saint-Germain": "ПСЖ", "Rennais": "Ренн",
    "Strasbourg": "Страсбург", "Toulouse": "Тулуза", "Troyes": "Труа", "Nantes": "Нант",
    "Metz": "Метц",
    # Нидерланды, Португалия
    "AZ Alkmaar": "АЗ", "Ajax": "Аякс", "Feyenoord": "Фейеноорд", "PSV": "ПСВ",
    "Twente": "Твенте", "Utrecht": "Утрехт", "Sparta Rotterdam": "Спарта Р",
    "Willem II": "Виллем II", "Telstar": "Телстар", "Heerenveen": "Херенвен",
    "Groningen": "Гронинген", "Go Ahead Eagles": "Гоу Эхед Иглз", "NEC": "НЕК",
    "Benfica": "Бенфика", "Porto": "Порту", "Sporting CP": "Спортинг", "Braga": "Брага",
    "Vitoria Guimaraes": "Витория Гимарайнш",
}


@lru_cache(maxsize=2048)
def ru(name: str) -> str:
    from .style import short
    key = tm.best_match(name, RU, threshold=0.85)
    return RU[key] if key else short(name)
