"""One-time catalogue content, independent of user inventory and Boosty entitlements."""

# Existing item ids and administrator-edited values must never be repurposed.
OPENING_COLLECTION = (
    ("theme", "Британский зелёный", "British racing green", "#009977", "common", 12),
    ("theme", "Ультрамарин", "Ultramarine", "#4466ff", "common", 15),
    ("theme", "Папайя", "Papaya", "#ff7800", "common", 18),
    ("theme", "Сакура", "Sakura", "#ed5d9c", "common", 20),
    ("theme", "Сумерки", "After dusk", "#9541eb", "rare", 30),
    ("theme", "Ледник", "Glacier", "#008fc5", "rare", 30),
    ("livery", "Спелая вишня", "Cherry red", "#f52048", "common", 12),
    ("livery", "Лайм", "Lime", "#a4ef24", "common", 15),
    ("livery", "Кобальтовый вихрь", "Cobalt rush", "#3761ff", "common", 18),
    ("livery", "Медная стрела", "Copper arrow", "#fc742d", "common", 22),
    ("livery", "Аметист", "Amethyst", "#b563ff", "rare", 30),
    ("livery", "Жёлтый флаг", "Yellow flag", "#ffcf22", "rare", 35),
    ("helmet", "Мандарин", "Tangerine", "#ff8000", "rare", 35),
    ("helmet", "Кислотный зелёный", "Acid green", "#90f72c", "rare", 40),
    ("helmet", "Лазурь", "Azure", "#05b4f1", "rare", 45),
    ("helmet", "Спектр", "Spectrum", "#ad45ff", "epic", 80),
    ("helmet", "Розовый старт", "Pink start", "#ff4498", "epic", 90),
    ("suit", "Оранжевый пит-лейн", "Orange pit lane", "#ff8000", "rare", 35),
    ("suit", "Зелёный сигнал", "Green light", "#4cde76", "rare", 40),
    ("suit", "Синяя волна", "Blue wave", "#049de8", "rare", 45),
    ("suit", "Фиолетовый сектор", "Purple sector", "#a146ff", "epic", 75),
    ("suit", "Графит и роза", "Graphite and rose", "#f74694", "epic", 85),
    ("background", "Северное сияние", "Northern lights", "#1ab992", "rare", 40),
    ("background", "Закат в пустыне", "Desert sunset", "#fc7931", "rare", 50),
    ("frame", "Голубой лёд", "Blue ice", "#38bfff", "rare", 50),
    ("frame", "Индиго", "Indigo", "#ad68ff", "epic", 80),
    ("title", "На поуле", "On pole", "#6698ff", "rare", 55),
    ("title", "Последний круг", "Final lap", "#f4be4e", "epic", 90),
    ("highlight", "Мятный след", "Mint slipstream", "#00cea9", "epic", 125),
    ("highlight", "Неоновый вираж", "Neon bend", "#aa6bff", "epic", 150),
    ("highlight", "Огненный след", "Fire trail", "#ff623e", "legendary", 210),
    ("highlight", "Золотая полоса", "Gold streak", "#e7ae2e", "legendary", 280),
)


async def install(conn):
    # Runs inside the migration lock. This is data for the existing v12 schema.
    await conn.execute("CREATE TABLE IF NOT EXISTS tt_collections(code TEXT PRIMARY KEY)")
    marker = await conn.execute("INSERT OR IGNORE INTO tt_collections VALUES('paddock-1')")
    if marker.rowcount:
        await conn.executemany(
            "INSERT INTO tt_items(category,name,english,color,rarity,price) VALUES(?,?,?,?,?,?)",
            OPENING_COLLECTION,
        )
