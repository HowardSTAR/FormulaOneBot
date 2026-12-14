import json

# Installation defaults only. Administrators edit the stored policy.
DEFAULTS = {
    "places": [25, 18, 15, 12, 10, 8, 6, 4, 2, 1],
    "early": 1,
    "onboarding": 10,
    "game": 1,
    "daily_limit": 1,
    "weekly_limit": 3,
    "streak": 5,
    "rounds": 5,
    "achievement": 2,
    "daily": 1,
    "event": 2,
}


async def upgrade(conn):
    for sql in (
        """CREATE TABLE tt_policy(id INTEGER PRIMARY KEY CHECK(id=1), rules TEXT NOT NULL, version INTEGER DEFAULT 1)""",
        """CREATE TABLE tt_wallet(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER UNIQUE NOT NULL,
            balance INTEGER NOT NULL DEFAULT 0 CHECK(balance>=0), debt INTEGER NOT NULL DEFAULT 0 CHECK(debt>=0))""",
        """CREATE TABLE tt_ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, wallet INTEGER NOT NULL REFERENCES tt_wallet(id),
            kind TEXT NOT NULL, reference TEXT NOT NULL, amount INTEGER NOT NULL, balance INTEGER NOT NULL,
            debt INTEGER NOT NULL, nonce TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(wallet,nonce))""",
        "CREATE INDEX tt_events ON tt_ledger(wallet,kind,created)",
        """CREATE TRIGGER tt_no_edit BEFORE UPDATE ON tt_ledger BEGIN SELECT RAISE(ABORT,'immutable'); END""",
        """CREATE TRIGGER tt_no_remove BEFORE DELETE ON tt_ledger BEGIN SELECT RAISE(ABORT,'immutable'); END""",
        # SQLite REPLACE can bypass delete triggers when recursive_triggers is off.
        """CREATE TRIGGER tt_no_replace BEFORE INSERT ON tt_ledger
           WHEN EXISTS(SELECT 1 FROM tt_ledger WHERE id=NEW.id OR (wallet=NEW.wallet AND nonce=NEW.nonce))
           BEGIN SELECT RAISE(ABORT,'immutable'); END""",
        """CREATE TABLE tt_rounds(season INTEGER,round INTEGER,policy TEXT,revision INTEGER DEFAULT 0,scores_hash TEXT,
            PRIMARY KEY(season,round))""",
        """INSERT INTO tt_rounds(season,round) SELECT season,round FROM prediction_round_results
            UNION SELECT season,round FROM race_predictions""",
        """CREATE TABLE tt_submissions(seq INTEGER PRIMARY KEY AUTOINCREMENT, season INTEGER,round INTEGER,
            user_id INTEGER,changed INTEGER,fingerprint TEXT,complete INTEGER,UNIQUE(season,round,user_id))""",
        """CREATE TABLE tt_awards(season INTEGER,round INTEGER,user_id INTEGER,
            place INTEGER,prize INTEGER,bonus INTEGER,PRIMARY KEY(season,round,user_id))""",
    ):
        await conn.execute(sql)
    await conn.execute("INSERT INTO tt_policy(id,rules) VALUES(1,?)", (json.dumps(DEFAULTS),))
