"""Named cities use civil time. Fixed UTC offsets remain an explicit choice."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

REGIONS = {
    "europe": ("Европа", "Europe"),
    "america": ("Америка", "Americas"),
    "asia": ("Азия", "Asia"),
    "africa": ("Африка", "Africa"),
    "pacific": ("Океания", "Oceania"),
    "utc": ("Фиксированный UTC", "Fixed UTC offset"),
}
CITIES = {
    "europe": (
        ("Москва", "Moscow", "Europe/Moscow"), ("Минск", "Minsk", "Europe/Minsk"),
        ("Лондон", "London", "Europe/London"), ("Берлин", "Berlin", "Europe/Berlin"),
        ("Париж", "Paris", "Europe/Paris"), ("Рим", "Rome", "Europe/Rome"),
        ("Киев", "Kyiv", "Europe/Kyiv"), ("Афины", "Athens", "Europe/Athens"),
        ("Хельсинки", "Helsinki", "Europe/Helsinki"), ("Стамбул", "Istanbul", "Europe/Istanbul"),
        ("Рейкьявик", "Reykjavík", "Atlantic/Reykjavik"), ("Понта-Делгада", "Ponta Delgada", "Atlantic/Azores"),
        ("Мадрид", "Madrid", "Europe/Madrid"), ("Варшава", "Warsaw", "Europe/Warsaw"),
        ("Лиссабон", "Lisbon", "Europe/Lisbon"), ("Рига", "Riga", "Europe/Riga"),
    ),
    "america": (
        ("Нью-Йорк", "New York", "America/New_York"), ("Чикаго", "Chicago", "America/Chicago"),
        ("Лос-Анджелес", "Los Angeles", "America/Los_Angeles"), ("Ванкувер", "Vancouver", "America/Vancouver"),
        ("Денвер", "Denver", "America/Denver"), ("Финикс", "Phoenix", "America/Phoenix"),
        ("Анкоридж", "Anchorage", "America/Anchorage"), ("Нуук", "Nuuk", "America/Nuuk"),
        ("Эдмонтон", "Edmonton", "America/Edmonton"), ("Оттава", "Ottawa", "America/Toronto"),
        ("Мехико", "Mexico City", "America/Mexico_City"), ("Тихуана", "Tijuana", "America/Tijuana"),
        ("Гватемала", "Guatemala", "America/Guatemala"), ("Богота", "Bogotá", "America/Bogota"),
        ("Каракас", "Caracas", "America/Caracas"), ("Ла-Пас", "La Paz", "America/La_Paz"),
        ("Сантьяго", "Santiago", "America/Santiago"), ("Бразилиа", "Brasília", "America/Sao_Paulo"),
        ("Монтевидео", "Montevideo", "America/Montevideo"), ("Буэнос-Айрес", "Buenos Aires", "America/Argentina/Buenos_Aires"),
        ("Норонья", "Noronha", "America/Noronha"), ("Южная Георгия", "South Georgia", "Atlantic/South_Georgia"),
    ),
    "asia": (
        ("Тбилиси", "Tbilisi", "Asia/Tbilisi"), ("Баку", "Baku", "Asia/Baku"),
        ("Эр-Рияд", "Riyadh", "Asia/Riyadh"), ("Абу-Даби", "Abu Dhabi", "Asia/Dubai"),
        ("Ереван", "Yerevan", "Asia/Yerevan"), ("Екатеринбург", "Yekaterinburg", "Asia/Yekaterinburg"),
        ("Ташкент", "Tashkent", "Asia/Tashkent"), ("Астана", "Astana", "Asia/Almaty"),
        ("Бишкек", "Bishkek", "Asia/Bishkek"), ("Исламабад", "Islamabad", "Asia/Karachi"),
        ("Мале", "Malé", "Indian/Maldives"), ("Дакка", "Dhaka", "Asia/Dhaka"),
        ("Бангкок", "Bangkok", "Asia/Bangkok"), ("Джакарта", "Jakarta", "Asia/Jakarta"),
        ("Пномпень", "Phnom Penh", "Asia/Phnom_Penh"), ("Пекин", "Beijing", "Asia/Shanghai"),
        ("Сингапур", "Singapore", "Asia/Singapore"), ("Куала-Лумпур", "Kuala Lumpur", "Asia/Kuala_Lumpur"),
        ("Токио", "Tokyo", "Asia/Tokyo"), ("Сеул", "Seoul", "Asia/Seoul"),
        ("Пхеньян", "Pyongyang", "Asia/Pyongyang"), ("Владивосток", "Vladivostok", "Asia/Vladivostok"),
        ("Магадан", "Magadan", "Asia/Magadan"), ("Дели", "Delhi", "Asia/Kolkata"),
    ),
    "africa": (
        ("Аккра", "Accra", "Africa/Accra"), ("Прая", "Praia", "Atlantic/Cape_Verde"),
        ("Каир", "Cairo", "Africa/Cairo"), ("Кейптаун", "Cape Town", "Africa/Johannesburg"),
        ("Найроби", "Nairobi", "Africa/Nairobi"), ("Касабланка", "Casablanca", "Africa/Casablanca"),
    ),
    "pacific": (
        ("Канберра", "Canberra", "Australia/Sydney"), ("Веллингтон", "Wellington", "Pacific/Auckland"),
        ("Хониара", "Honiara", "Pacific/Guadalcanal"), ("Нумеа", "Nouméa", "Pacific/Noumea"),
        ("Сува", "Suva", "Pacific/Fiji"), ("Тарава", "Tarawa", "Pacific/Tarawa"),
        ("Паго-Паго", "Pago Pago", "Pacific/Pago_Pago"), ("Гонолулу", "Honolulu", "Pacific/Honolulu"),
        ("Папеэте", "Papeete", "Pacific/Tahiti"), ("Гамбьер", "Gambier", "Pacific/Gambier"),
        ("Порт-Морсби", "Port Moresby", "Pacific/Port_Moresby"),
    ),
}
FIXED = {
    f"UTC{hour:+}" if hour else "UTC": f"Etc/GMT{-hour:+}" if hour else "UTC"
    for hour in range(-12, 15)
}
CITIES["utc"] = tuple((label, label, zone) for label, zone in FIXED.items())
LABELS = {zone: (ru, en) for rows in CITIES.values() for ru, en, zone in rows}


def get_tz_keyboard(language="ru", region="europe"):
    en = int(language == "en")
    cities = [InlineKeyboardButton(text=item[en], callback_data=f"set_tz:{item[2]}") for item in CITIES[region]]
    regions = [InlineKeyboardButton(text=labels[en], callback_data=f"zones:{key}")
               for key, labels in REGIONS.items() if key != region]
    width = 3 if region == "utc" else 2
    rows = [cities[i:i+width] for i in range(0, len(cities), width)]
    rows.extend(regions[i:i+2] for i in range(0, len(regions), 2))
    rows.append([InlineKeyboardButton(text="« Back" if en else "« Назад", callback_data="back_to_settings")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
