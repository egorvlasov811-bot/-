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
    "Vitoria Guimaraes": "Витория Гимарайнш", "Torreense": "Торренсе",
    # еврокубки
    "Galatasaray": "Галатасарай", "Fenerbahce": "Фенербахче", "Besiktas": "Бешикташ",
    "Trabzonspor": "Трабзонспор", "Basaksehir": "Башакшехир",
    "Olympiakos Piraeus": "Олимпиакос", "Panathinaikos": "Панатинаикос",
    "PAOK": "ПАОК", "AEK Athens": "АЕК", "OFI Crete": "ОФИ",
    "Celtic": "Селтик", "Rangers": "Рейнджерс", "Hearts": "Хартс", "Aberdeen": "Абердин",
    "Sturm Graz": "Штурм", "Salzburg": "Зальцбург", "Rapid Wien": "Рапид",
    "LASK": "ЛАСК", "Austria Wien": "Аустрия",
    "Club Brugge": "Брюгге", "Anderlecht": "Андерлехт", "Union Saint-Gilloise": "Юнион СЖ",
    "Genk": "Генк", "Gent": "Гент", "Antwerp": "Антверпен", "Standard Liege": "Стандард",
    "Slavia Praha": "Славия", "Sparta Prague": "Спарта П", "Viktoria Plzen": "Пльзень",
    "Dinamo Zagreb": "Динамо З", "Hajduk Split": "Хайдук", "Rijeka": "Риека",
    "Ferencvaros": "Ференцварош", "Red Star Belgrade": "Црвена Звезда",
    "Partizan": "Партизан", "Lech Poznan": "Лех", "Legia Warsaw": "Легия",
    "Jagiellonia Bialystok": "Ягеллония", "Rakow Czestochowa": "Ракув",
    "Omonoia": "Омония", "APOEL": "АПОЭЛ", "Pafos": "Пафос",
    "Maccabi Tel Aviv": "Маккаби Т-А", "Maccabi Haifa": "Маккаби Х",
    "Hapoel Beer Sheva": "Хапоэль Б-Ш", "Ludogorets": "Лудогорец",
    "Levski Sofia": "Левски", "Celje": "Целе", "Olimpija Ljubljana": "Олимпия Л",
    "Bodo/Glimt": "Будё-Глимт", "Molde": "Молде", "Lillestrom": "Лиллестрём",
    "Brann": "Бранн", "Rosenborg": "Русенборг", "Malmo FF": "Мальмё",
    "Midtjylland": "Мидтьюлланн", "FC Copenhagen": "Копенгаген", "Brondby": "Брондбю",
    "Young Boys": "Янг Бойз", "Basel": "Базель", "Lugano": "Лугано",
    "Shakhtar Donetsk": "Шахтёр", "Dynamo Kyiv": "Динамо К", "Qarabag": "Карабах",
    "Sabah": "Сабах", "Kairat": "Кайрат", "Ararat-Armenia": "Арарат-Армения",
    "FCSB": "ФКСБ", "CFR Cluj": "ЧФР Клуж", "Slovan Bratislava": "Слован",
    "Shamrock Rovers": "Шэмрок Роверс",
    # NHL
    "Anaheim Ducks": "Анахайм", "Boston Bruins": "Бостон", "Buffalo Sabres": "Баффало",
    "Calgary Flames": "Калгари", "Carolina Hurricanes": "Каролина",
    "Chicago Blackhawks": "Чикаго Блэкхокс", "Colorado Avalanche": "Колорадо",
    "Columbus Blue Jackets": "Коламбус", "Dallas Stars": "Даллас",
    "Detroit Red Wings": "Детройт", "Edmonton Oilers": "Эдмонтон",
    "Florida Panthers": "Флорида", "Los Angeles Kings": "Лос-Анджелес",
    "Minnesota Wild": "Миннесота", "Montreal Canadiens": "Монреаль",
    "Nashville Predators": "Нэшвилл", "New Jersey Devils": "Нью-Джерси",
    "New York Islanders": "Айлендерс", "New York Rangers": "Рейнджерс",
    "Ottawa Senators": "Оттава", "Philadelphia Flyers": "Филадельфия",
    "Pittsburgh Penguins": "Питтсбург", "San Jose Sharks": "Сан-Хосе",
    "Seattle Kraken": "Сиэтл", "St Louis Blues": "Сент-Луис",
    "Tampa Bay Lightning": "Тампа", "Toronto Maple Leafs": "Торонто",
    "Utah Mammoth": "Юта", "Vancouver Canucks": "Ванкувер",
    "Vegas Golden Knights": "Вегас", "Washington Capitals": "Вашингтон Кэпиталз",
    "Winnipeg Jets": "Виннипег",
    # NBA
    "Atlanta Hawks": "Атланта", "Boston Celtics": "Бостон Селтикс",
    "Brooklyn Nets": "Бруклин", "Charlotte Hornets": "Шарлотт", "Chicago Bulls": "Чикаго Буллз",
    "Cleveland Cavaliers": "Кливленд", "Dallas Mavericks": "Даллас Маверикс",
    "Denver Nuggets": "Денвер", "Detroit Pistons": "Детройт Пистонс",
    "Golden State Warriors": "Голден Стэйт", "Houston Rockets": "Хьюстон",
    "Indiana Pacers": "Индиана", "LA Clippers": "Клипперс", "Los Angeles Lakers": "Лейкерс",
    "Memphis Grizzlies": "Мемфис", "Miami Heat": "Майами", "Milwaukee Bucks": "Милуоки",
    "Minnesota Timberwolves": "Миннесота Тимбервулвз", "New Orleans Pelicans": "Нью-Орлеан",
    "New York Knicks": "Нью-Йорк Никс", "Oklahoma City Thunder": "Оклахома",
    "Orlando Magic": "Орландо", "Philadelphia 76ers": "Филадельфия Сиксерс",
    "Phoenix Suns": "Финикс", "Portland Trail Blazers": "Портленд",
    "Sacramento Kings": "Сакраменто", "San Antonio Spurs": "Сан-Антонио",
    "Toronto Raptors": "Торонто Рэпторс", "Utah Jazz": "Юта Джаз",
    "Washington Wizards": "Вашингтон Уизардс",
}


@lru_cache(maxsize=2048)
def ru(name: str) -> str:
    from .style import short
    key = tm.best_match(name, RU, threshold=0.85)
    return RU[key] if key else short(name)
