from unittest.mock import AsyncMock

import pytest
from aiogram.types import InputMediaPhoto


@pytest.fixture
async def sound_db(db_session):
    conn = db_session.conn
    await conn.executemany(
        "INSERT INTO users(id, telegram_id, timezone, notifications_enabled, results_spoiler, archived_at, language) "
        "VALUES(?, ?, 'UTC', ?, ?, ?, ?)",
        [(1, 101, 0, 0, None, 'en'), (2, 102, 1, 1, None, None), (3, 103, 0, 0, 'archived', 'ru')],
    )
    await conn.executemany("INSERT INTO favorite_drivers(user_id, driver_code) VALUES(?, ?)", [(1, 'STR'), (3, 'VER')])
    await conn.commit()
    return conn


@pytest.mark.asyncio
async def test_silent_users_remain_recipients(sound_db):
    from app.utils.notifications import get_users_with_settings
    from app.db import get_users_favorites_for_notifications
    recipients = await get_users_with_settings(True)
    assert {u[0]: (u[5], u[7]) for u in recipients} == {101: (0, 'en'), 102: (1, None)}
    assert set(await get_users_favorites_for_notifications(True)) == {101}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['message', 'photo', 'media_group'])
@pytest.mark.parametrize('chat_id,quiet,expected', [(101,False,True),(102,False,False),(102,True,True),(-100,False,False)])
async def test_delivery_and_sound(sound_db, kind, chat_id, quiet, expected):
    from app.utils import safe_send as s
    bot = AsyncMock()
    options = {'disable_notification': quiet}
    if kind == 'message':
        success = await s.safe_send_message(bot, chat_id, 'New event', **options)
    elif kind == 'photo':
        success = await s.safe_send_photo(bot, chat_id, b'photo', **options)
    else:
        success = await s.safe_send_media_group(bot, chat_id, [InputMediaPhoto(media='a'), InputMediaPhoto(media='b')], **options)
    assert success
    method = getattr(bot, f'send_{kind}')
    method.assert_awaited_once()
    assert method.await_args.kwargs['disable_notification'] is expected
