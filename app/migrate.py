"""Validate the deployed PostgreSQL schema or explicitly install an empty one."""
import argparse
import asyncio


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--upgrade", action="store_true", help="Apply versioned migrations")
    action.add_argument("--init", action="store_true", help="Install the baseline in an empty schema")
    args = parser.parse_args()
    from app.db import db
    from app.migrations import initialize_empty, upgrade
    from app.postgres import dsn
    if args.init:
        initialize_empty(dsn())
    elif args.upgrade:
        upgrade(dsn())
    try:
        await db.initialize()
    finally:
        await db.close()


if __name__ == '__main__':
    asyncio.run(main())
