"""
Тесты функций базы данных.
"""
import pytest


@pytest.mark.asyncio
async def test_get_or_create_user(db_session):
    """get_or_create_user создаёт пользователя при первом обращении."""
    from app.db import get_or_create_user

    user_id = await get_or_create_user(telegram_id=12345678)
    assert user_id > 0

    # Повторный вызов возвращает тот же id
    user_id2 = await get_or_create_user(telegram_id=12345678)
    assert user_id == user_id2


@pytest.mark.asyncio
async def test_get_user_settings_default(db_session):
    """get_user_settings возвращает настройки по умолчанию."""
    from app.db import get_user_settings

    settings = await get_user_settings(telegram_id=999888)
    assert "timezone" in settings
    assert "notify_before" in settings
    assert "notifications_enabled" in settings
    assert settings["results_spoiler"] is False
    assert settings["timezone"] in ("Europe/Moscow", "UTC") or settings["timezone"].startswith("Etc/")


@pytest.mark.asyncio
async def test_update_user_setting(db_session):
    """update_user_setting сохраняет значение."""
    from app.db import get_user_settings, update_user_setting, get_or_create_user

    await get_or_create_user(telegram_id=111222)
    await update_user_setting(111222, "timezone", "Europe/Moscow")
    await update_user_setting(111222, "notify_before", 120)
    await update_user_setting(111222, "results_spoiler", 1)

    settings = await get_user_settings(111222)
    assert settings["timezone"] == "Europe/Moscow"
    assert settings["notify_before"] == 120
    assert settings["results_spoiler"] is True


@pytest.mark.asyncio
async def test_favorite_drivers(db_session):
    """Добавление и удаление избранных пилотов."""
    from app.db import (
        add_favorite_driver,
        remove_favorite_driver,
        get_favorite_drivers,
        get_or_create_user,
    )

    await get_or_create_user(telegram_id=333444)
    await add_favorite_driver(333444, "VER")
    await add_favorite_driver(333444, "NOR")

    favs = await get_favorite_drivers(333444)
    assert set(favs) == {"VER", "NOR"}

    await remove_favorite_driver(333444, "VER")
    favs = await get_favorite_drivers(333444)
    assert favs == ["NOR"]


@pytest.mark.asyncio
async def test_favorite_teams(db_session):
    """Добавление и удаление избранных команд."""
    from app.db import (
        add_favorite_team,
        remove_favorite_team,
        get_favorite_teams,
        get_or_create_user,
    )

    await get_or_create_user(telegram_id=555666)
    await add_favorite_team(555666, "Red Bull")
    await add_favorite_team(555666, "Ferrari")

    favs = await get_favorite_teams(555666)
    assert set(favs) == {"Red Bull", "Ferrari"}

    await remove_favorite_team(555666, "Red Bull")
    favs = await get_favorite_teams(555666)
    assert favs == ["Ferrari"]


@pytest.mark.asyncio
async def test_race_votes(db_session):
    """Сохранение и получение оценок гонок."""
    from app.db import save_race_vote, get_user_votes, get_or_create_user

    await get_or_create_user(telegram_id=777888)
    await save_race_vote(777888, 2024, 1, 5)
    await save_race_vote(777888, 2024, 2, 4)

    race_votes, driver_votes = await get_user_votes(777888, 2024)
    assert race_votes[1] == 5
    assert race_votes[2] == 4


@pytest.mark.asyncio
async def test_driver_votes(db_session):
    """Сохранение и получение голосов за пилота дня."""
    from app.db import save_driver_vote, get_user_votes, get_or_create_user

    await get_or_create_user(telegram_id=999000)
    await save_driver_vote(999000, 2024, 1, "VER")

    race_votes, driver_votes = await get_user_votes(999000, 2024)
    assert driver_votes[1] == "VER"


@pytest.mark.asyncio
async def test_get_race_vote_stats(db_session):
    """get_race_vote_stats возвращает средние оценки."""
    from app.db import save_race_vote, get_race_vote_stats, get_or_create_user

    await get_or_create_user(telegram_id=111333)
    await save_race_vote(111333, 2024, 1, 5)
    await save_race_vote(111333, 2024, 1, 3)

    stats = await get_race_vote_stats(2024)
    assert stats == [(1, 3.0, 1)]  # Updating a vote replaces it; it must not count twice.


@pytest.mark.asyncio
async def test_get_driver_vote_stats(db_session):
    """get_driver_vote_stats возвращает голоса за пилотов."""
    from app.db import save_driver_vote, get_driver_vote_stats, get_or_create_user

    await get_or_create_user(telegram_id=222444)
    await save_driver_vote(222444, 2024, 1, "VER")
    await save_driver_vote(222444, 2024, 2, "VER")

    stats = await get_driver_vote_stats(2024)
    assert stats == [("VER", 2)]


@pytest.mark.asyncio
async def test_get_driver_vote_round_winners(db_session):
    """Победитель «Пилота дня» рассчитывается отдельно для каждого этапа."""
    from app.db import get_driver_vote_round_winners, save_driver_vote

    season = 2037
    await save_driver_vote(101001, season, 1, "VER")
    await save_driver_vote(101002, season, 1, "VER")
    await save_driver_vote(101003, season, 1, "NOR")
    await save_driver_vote(101001, season, 2, "LEC")

    assert await get_driver_vote_round_winners(season) == [
        (1, "VER", 2),
        (2, "LEC", 1),
    ]


async def test_vote_cannot_commit_another_tasks_write(db_session):
    import asyncio
    from app.db import get_or_create_user, save_race_vote_for_user_id

    uid = await get_or_create_user(99921)
    with pytest.raises(RuntimeError, match="abort"):
        async with db_session.transaction() as writer:
            await writer.execute("UPDATE users SET display_name='uncommitted' WHERE id=?", (uid,))
            other = asyncio.create_task(save_race_vote_for_user_id(uid, 2025, 1, 4))
            await asyncio.sleep(0)
            assert not other.done()
            raise RuntimeError("abort")
    await asyncio.wait_for(other, timeout=3)
    row = await (await db_session.conn.execute(
        "SELECT display_name, rating FROM users JOIN race_votes ON users.id=user_id WHERE user_id=?", (uid,)
    )).fetchone()
    assert row[0] != "uncommitted" and row[1] == 4


@pytest.mark.asyncio
async def test_race_score_checks_consent_inside_write_transaction(db_session):
    from app.db import save_race_game_score, upsert_reaction_profile

    await upsert_reaction_profile(99121, "Pilot", participate=True)
    from contextlib import AsyncExitStack
    async with AsyncExitStack() as stack:
        reader = db_session.conn
        if db_session.postgres:
            reader = await stack.enter_async_context(db_session.session())
        await reader.execute("BEGIN ISOLATION LEVEL REPEATABLE READ" if db_session.postgres else "BEGIN")
        try:
            assert (await (await reader.execute(
                "SELECT leaderboard_opt_in FROM reaction_leaderboard_profiles WHERE telegram_id=99121"
            )).fetchone())[0] == 1
            async with db_session.transaction() as writer:
                await writer.execute("UPDATE reaction_leaderboard_profiles SET leaderboard_opt_in=0 WHERE telegram_id=99121")
            assert await save_race_game_score(99121, 81000) is False
        finally:
            await reader.rollback()
        assert not await (await reader.execute("SELECT id FROM race_game_scores WHERE telegram_id=99121")).fetchone()
