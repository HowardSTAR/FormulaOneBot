async def upgrade(conn):
    await conn.execute("""CREATE TABLE fan_preferences(
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        publish_results INTEGER NOT NULL DEFAULT 0,
        team TEXT, season INTEGER, team_colors INTEGER NOT NULL DEFAULT 0,
        experience TEXT, guide_step INTEGER DEFAULT 0, guide_status TEXT
    )""")
    # Existing accounts never enter the first-run flow automatically.
    await conn.execute("INSERT INTO fan_preferences(user_id,guide_status) SELECT id,'existing' FROM users")
