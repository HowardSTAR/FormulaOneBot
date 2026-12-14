async def upgrade(conn):
    await conn.execute("""CREATE TABLE tt_items(id INTEGER PRIMARY KEY, category TEXT NOT NULL, name TEXT NOT NULL,
        english TEXT NOT NULL, color TEXT NOT NULL, rarity TEXT NOT NULL, price INTEGER NOT NULL CHECK(price>0),
        active INTEGER DEFAULT 1, start INTEGER, end INTEGER, version INTEGER DEFAULT 1)""")
    await conn.execute("""CREATE TABLE tt_inventory(user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
        item INTEGER REFERENCES tt_items(id),category TEXT NOT NULL,purchase INTEGER REFERENCES tt_ledger(id),
        equipped INTEGER DEFAULT 0,PRIMARY KEY(user_id,item))""")
    await conn.execute("CREATE UNIQUE INDEX tt_slot ON tt_inventory(user_id,category) WHERE equipped=1")
    await conn.executemany(
        "INSERT INTO tt_items(category,name,english,color,rarity,price) VALUES(?,?,?,?,?,?)",
        [
            ("frame", "Красная линия", "Redline", "#f4493e", "common", 10),
            ("title", "На апексе", "On the apex", "#41d3ae", "common", 15),
            ("background", "Мокрый асфальт", "Wet tarmac", "#387ccb", "rare", 35),
            ("frame", "Полярный круг", "Arctic circle", "#43f4dc", "rare", 45),
            ("background", "Ночная квалификация", "Night qualifying", "#9251ef", "epic", 85),
            ("title", "Мастер дождя", "Rain master", "#7cc5ff", "epic", 100),
            ("frame", "Золотой сектор", "Golden sector", "#f4be4e", "legendary", 225),
        ],
    )
