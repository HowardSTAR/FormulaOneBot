import pytest

from app.db import db, set_reminder_sent, was_reminder_sent, set_last_notified_quali_round, get_last_notified_quali_round


@pytest.mark.asyncio
async def test_receipt_survives_stale_read_on_shared_connection(db_session):
    async with db_session.session() as stale_reader:
        await stale_reader.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        await (await stale_reader.execute("SELECT * FROM event_reminder_sent")).fetchall()
        async with db_session.session() as other_writer:
            await other_writer.execute("INSERT INTO users(telegram_id) VALUES(123)")
            await other_writer.commit()

        await set_reminder_sent(123, 2026, 15, False, 20000)
        assert await was_reminder_sent(123, 2026, 15, False, 20000)
        await set_last_notified_quali_round(2026, 15)
        assert await get_last_notified_quali_round(2026) == 15
        await stale_reader.rollback()
