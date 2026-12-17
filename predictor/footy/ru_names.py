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
    # еврокубки и прочие лиги (дополнение 22.10)
    "AGF Aarhus": "Орхус", "Academico Viseu": "Академику Визеу", "Alverca": "Алверка",
    "Arouca": "Арока", "Cambuur": "Камбюр", "Casa Pia": "Каза Пия", "Den Haag": "Ден Хааг",
    "Estoril": "Эшторил", "Estrela": "Эштрела", "Excelsior": "Эксельсиор",
    "FC Iberia 1999": "Иберия 1999", "FC Nordsjaelland": "Норшелланн", "FC Thun": "Тун",
    "FK Borac Banja Luka": "Борац", "FK Jablonec": "Яблонец", "FK Kauno Žalgiris": "Жальгирис Каунас",
    "Famalicao": "Фамаликан", "For Sittard": "Фортуна Ситтард", "Gil Vicente": "Жил Висенте",
    "Inter Club d'Escaldes": "Интер Эскальдес", "KF Egnatia": "Эгнатия", "KuPS Kuopio": "КуПС",
    "Lincoln Red Imps FC": "Линкольн Ред Импс", "Maritimo": "Маритиму",
    "Mjällby AIF": "Мьельбю", "Moreirense": "Морейренсе", "Nacional": "Насьонал",
    "Nijmegen": "НЕК", "NEC Nijmegen": "НЕК", "PFC CSKA Sofia": "ЦСКА София", "QPR": "КПР", "Riga FC": "Рига",
    "Rio Ave": "Риу Аве", "Santa Clara": "Санта-Клара", "Sint Truiden": "Синт-Трёйден",
    "Sp Lisbon": "Спортинг", "Universitatea Craiova": "Университатя Крайова",
    "Viking FK": "Викинг", "West Brom": "Вест Бромвич", "Willem II": "Виллем II",
    "Zwolle": "Зволле",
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
    # КХЛ (каркас: английские названия будущих источников -> русские;
    # Пари/Фонбет отдают КХЛ сразу по-русски)
    "SKA St. Petersburg": "СКА", "CSKA Moscow": "ЦСКА", "Ak Bars Kazan": "Ак Барс",
    "Avangard Omsk": "Авангард", "Metallurg Magnitogorsk": "Металлург Мг",
    "Salavat Yulaev Ufa": "Салават Юлаев", "Lokomotiv Yaroslavl": "Локомотив",
    "Dynamo Moscow": "Динамо М", "Spartak Moscow": "Спартак М",
    "Torpedo Nizhny Novgorod": "Торпедо НН", "Severstal Cherepovets": "Северсталь",
    "Traktor Chelyabinsk": "Трактор", "Avtomobilist Yekaterinburg": "Автомобилист",
    "Neftekhimik Nizhnekamsk": "Нефтехимик", "Sibir Novosibirsk": "Сибирь",
    "Amur Khabarovsk": "Амур", "Kunlun Red Star": "Куньлунь",
    "Barys Astana": "Барыс", "Dinamo Minsk": "Динамо Минск",
    "Admiral Vladivostok": "Адмирал", "Lada Togliatti": "Лада", "HC Sochi": "Сочи",
}


_LAT = [("shch", "щ"), ("sch", "ш"), ("tsch", "ч"), ("ch", "ч"), ("sh", "ш"), ("zh", "ж"),
        ("kh", "х"), ("ts", "ц"), ("ya", "я"), ("yu", "ю"), ("ja", "я"), ("ju", "ю"),
        ("ou", "у"), ("ph", "ф"), ("th", "т"), ("ck", "к"), ("qu", "кв"), ("ee", "и"),
        ("oo", "у"), ("ö", "ё"), ("ø", "ё"), ("ä", "е"), ("å", "о"), ("ü", "ю"),
        ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"),
        ("h", "х"), ("i", "и"), ("j", "й"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"),
        ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"),
        ("v", "в"), ("w", "в"), ("x", "кс"), ("y", "и"), ("z", "з")]
_SERVICE = {"fc", "fk", "sk", "aif", "kf", "pfc", "ac", "as", "cf", "sc", "cd", "afc", "nk",
            "if", "bk", "ik", "ff", "club", "de"}


def to_cyrillic(name: str) -> str:
    """Запасной вариант для клуба без перевода: транслит на кириллицу."""
    import unicodedata
    words = [w for w in name.split() if w.lower().strip(".") not in _SERVICE] or name.split()
    out = []
    for w in words:
        if not any("a" <= c.lower() <= "z" or c in "öøäåü" for c in w):
            out.append(w)
            continue
        low = "".join(c for c in unicodedata.normalize("NFKD", w.lower())
                      if not unicodedata.combining(c) or c in "öøäåü")
        res, i = "", 0
        while i < len(low):
            for a, b in _LAT:
                if low.startswith(a, i):
                    res, i = res + b, i + len(a)
                    break
            else:
                res, i = res + low[i], i + 1
        out.append(res[:1].upper() + res[1:])
    return " ".join(out)


@lru_cache(maxsize=None)   # 2048 мало: за день ~3300 команд, и LRU по кругу не попадал
def ru(name: str) -> str:
    from .style import short
    key = tm.best_match(name, RU, threshold=0.85)
    if key:
        return RU[key]
    s = short(name)
    return to_cyrillic(s) if any("a" <= c.lower() <= "z" for c in s) else s
