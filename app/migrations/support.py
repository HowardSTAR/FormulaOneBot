async def upgrade(conn):
    for sql in (
        """CREATE TABLE tickets(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            category TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'new', assigned INTEGER,
            revision INTEGER NOT NULL DEFAULT 0, touched INTEGER NOT NULL, created INTEGER NOT NULL)""",
        "CREATE INDEX tickets_owner ON tickets(owner,touched)",
        "CREATE INDEX tickets_time ON tickets(touched)",
        """CREATE TABLE ticket_posts(
            id INTEGER PRIMARY KEY, ticket INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
            actor INTEGER NOT NULL, staff INTEGER NOT NULL, body TEXT NOT NULL, kind TEXT NOT NULL,
            image BLOB, created INTEGER NOT NULL, nonce TEXT NOT NULL, UNIQUE(actor,nonce))""",
        "CREATE INDEX ticket_history ON ticket_posts(ticket,id)",
        "CREATE INDEX ticket_rate ON ticket_posts(actor,created)",
        """CREATE TABLE ticket_reads(ticket INTEGER REFERENCES tickets(id) ON DELETE CASCADE,
            reader INTEGER, last_id INTEGER, PRIMARY KEY(ticket,reader))""",
        """CREATE TABLE ticket_routes(chat INTEGER, message INTEGER, uid INTEGER REFERENCES users(id) ON DELETE CASCADE,
            action TEXT, ticket INTEGER, category TEXT, revision INTEGER, staff INTEGER, created INTEGER,
            PRIMARY KEY(chat,message))""",
        """CREATE TABLE ticket_drafts(token TEXT PRIMARY KEY, chat INTEGER, uid INTEGER REFERENCES users(id) ON DELETE CASCADE,
            action TEXT,ticket INTEGER,category TEXT,revision INTEGER,staff INTEGER,body TEXT,image BLOB,created INTEGER)""",
        "CREATE TABLE ticket_search(id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER,query TEXT,created INTEGER)",
        "CREATE INDEX ticket_route_ticket ON ticket_routes(ticket)",
        """CREATE TABLE ticket_buttons(chat INTEGER,message INTEGER,ticket INTEGER REFERENCES tickets(id) ON DELETE CASCADE,
            PRIMARY KEY(chat,message))""",
        """CREATE TABLE ticket_queue(post INTEGER REFERENCES ticket_posts(id) ON DELETE CASCADE,
            recipient INTEGER, attempts INTEGER DEFAULT 0, due INTEGER DEFAULT 0, PRIMARY KEY(post,recipient))""",
    ):
        await conn.execute(sql)
