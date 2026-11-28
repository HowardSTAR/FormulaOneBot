"""Home selections stay separate from following and are scoped to the account."""
import pytest


@pytest.mark.asyncio
async def test_home_selection_save_validate_and_remove(api_client):
    for code in ['VER', 'NOR', 'LEC']:
        assert (await api_client.post('/api/favorites/driver', json={'id': code})).status_code == 200
    for team in ['Ferrari', 'McLaren']:
        await api_client.post('/api/favorites/team', json={'id': team})
    chosen = {'drivers': ['LEC', 'VER'], 'teams': ['McLaren']}
    assert (await api_client.post('/api/favorites/home', json=chosen)).status_code == 200
    result = (await api_client.get('/api/favorites')).json()
    assert result['home'] == chosen
    assert set(result['drivers']) == {'LEC', 'VER', 'NOR'}
    assert set(result['teams']) == {'Ferrari', 'McLaren'}
    for invalid in [
        {'drivers': ['VER', 'VER'], 'teams': ['Ferrari']},
        {'drivers': ['OLD', 'NOR'], 'teams': ['Ferrari']},
        {'drivers': ['VER'], 'teams': ['Ferrari']},
        {'drivers': ['VER', 'NOR'], 'teams': ['Other']},
        {'drivers': ['VER', 'NOR', 'LEC'], 'teams': ['Ferrari']},
    ]:
        assert (await api_client.post('/api/favorites/home', json=invalid)).status_code == 422
        assert (await api_client.get('/api/favorites')).json()['home'] == chosen
    await api_client.post('/api/favorites/driver', json={'id': 'LEC'})
    await api_client.post('/api/favorites/team', json={'id': 'McLaren'})
    result = (await api_client.get('/api/favorites')).json()
    assert result['home'] == {'drivers': ['VER', 'NOR'], 'teams': ['Ferrari']}


@pytest.mark.asyncio
async def test_home_empty_and_account_isolation(api_client):
    assert (await api_client.get('/api/favorites')).json()['home'] == {'drivers': [], 'teams': []}
    assert (await api_client.post('/api/favorites/home', json={'drivers': [], 'teams': []})).status_code == 200
    from app.db import db, get_or_create_user
    other = await get_or_create_user(12345678)
    await db.conn.execute('INSERT INTO favorite_drivers VALUES (?,?)', (other, 'OTHER'))
    await db.conn.commit()
    assert (await api_client.post('/api/favorites/home', json={'drivers': ['OTHER'], 'teams': []})).status_code == 422


@pytest.mark.asyncio
async def test_legacy_red_bull_favorites_keep_home_choice_and_toggle_as_one(api_client):
    from app.db import db, get_favorite_teams, get_or_create_user

    user = await get_or_create_user(999888)
    async with db.transaction() as conn:
        await conn.executemany('INSERT INTO favorite_teams VALUES (?, ?)', [
            (user, 'Racing Bulls'), (user, 'Red Bull Racing'), (user, 'Red Bull'),
        ])
        await conn.execute('INSERT INTO home_favorites(user_id, drivers, teams) VALUES (?, ?, ?)',
                           (user, '[]', '["Red Bull Racing"]'))

    favorites = (await api_client.get('/api/favorites')).json()
    assert favorites['teams'] == ['Racing Bulls', 'Red Bull']
    assert favorites['home']['teams'] == ['Red Bull']
    assert await get_favorite_teams(999888) == favorites['teams']
    saved = await api_client.post('/api/favorites/home', json={'drivers': [], 'teams': ['Red Bull Racing']})
    assert saved.json() == {'drivers': [], 'teams': ['Red Bull']}

    removed = await api_client.post('/api/favorites/team', json={'id': 'Red Bull'})
    assert removed.json()['status'] == 'removed'
    assert (await api_client.get('/api/favorites')).json()['teams'] == ['Racing Bulls']
    async with db.transaction() as conn:
        await conn.execute('INSERT INTO favorite_teams VALUES (?, ?)', (user, 'Red Bull Racing'))
    assert (await api_client.get('/api/favorites')).json()['home']['teams'] == ['Red Bull']
    assert (await api_client.post('/api/favorites/team', json={'id': 'Red Bull'})).json()['status'] == 'removed'
    assert (await api_client.post('/api/favorites/team', json={'id': 'Oracle Red Bull Racing'})).json()['status'] == 'added'
    assert (await api_client.get('/api/favorites')).json()['teams'] == favorites['teams']
