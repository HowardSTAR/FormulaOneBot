"""Apply compatible PostgreSQL upgrades or explicitly initialize an empty schema."""
import argparse
import asyncio


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--upgrade", action="store_true", help="Apply versioned migrations")
    action.add_argument("--check", action="store_true", help="Validate without applying migrations")
    action.add_argument("--init", action="store_true", help="Install the baseline in an empty schema")
    args = parser.parse_args()
    from app.db import db
    from app.migrations import initialize_empty
    from app.postgres import dsn
    if args.init:
        initialize_empty(dsn())
    try:
        if args.init or args.check:
            await db.initialize()
        else:
            # The installed Compose service invokes app.migrate without flags.
            await db.init_tables()
    finally:
        await db.close()


if __name__ == '__main__':
    asyncio.run(main())
