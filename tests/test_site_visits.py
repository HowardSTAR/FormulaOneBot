from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.fixture
def api_client(api_client):
    api_client.cookies.set("f1hub_stats", "v1-yes")
    return api_client


@pytest.fixture(autouse=True)
def enable_optional_analytics(monkeypatch):
    monkeypatch.setenv('ANALYTICS_ENABLED', 'true')
    monkeypatch.setenv('POSTHOG_ENABLED', 'true')


@pytest.mark.asyncio
async def test_menu_records_public_visit_and_screen_view(api_client):
    from app.db import db

    visit = await api_client.post('/api/analytics/visit', json={'path': '/menu', 'platform': 'browser'})
    assert visit.status_code == 200
    event_id = str(uuid4())
    screen = await api_client.post('/api/analytics/event', json={
        'path': '/menu', 'platform': 'browser', 'event': 'screen_view', 'event_id': event_id,
    })
    assert screen.status_code == 200
    visitor = visit.cookies['turbotears_visitor']
    assert await (await db.conn.execute(
        'SELECT 1 FROM site_visits WHERE visitor_id=? AND path=?', (visitor, '/menu'),
    )).fetchone()
    assert await (await db.conn.execute(
        'SELECT 1 FROM ui_events WHERE event_id=? AND visitor_id=? AND path=?',
        (event_id, visitor, '/menu'),
    )).fetchone()


@pytest.mark.asyncio
async def test_guest_visits_deduplicate_and_metrics_include_new_guests(api_client, app_with_overrides):
    from app.api.admin_api import AdminContext, require_admin_session
    from app.db import get_or_create_user
    admin_id = await get_or_create_user(999888)
    app_with_overrides.dependency_overrides[require_admin_session] = lambda: AdminContext(id=admin_id, role="superadmin")
    for _ in range(3):
        result = await api_client.post('/api/analytics/visit', json={'path': '/race-game'})
        assert result.status_code == 200, result.text
    await api_client.post('/api/analytics/visit', json={'path': '/wiki'})
    async with AsyncClient(transport=ASGITransport(app=app_with_overrides), base_url='http://guest', cookies={'f1hub_stats':'v1-yes'}) as guest:
        assert (await guest.post('/api/analytics/visit', json={'path': '/race-game'})).status_code == 200
    metrics = (await api_client.get('/api/admin/metrics')).json()['visits']
    assert metrics['visitors'] == 2
    assert metrics['guests'] == 2
    assert metrics['signed_in'] == 0
    assert metrics['page_visits'] == 3
    assert metrics['top_pages'][0] == {'path': '/race-game', 'visitors': 2}


@pytest.mark.asyncio
async def test_visit_does_not_accept_search_parameters_or_cross_site_posts(api_client):
    assert (await api_client.post('/api/analytics/visit', json={'path': '/?email=private'})).status_code == 422
    assert (await api_client.post('/api/analytics/visit', json={'path': '/'}, headers={'sec-fetch-site': 'cross-site'})).status_code == 403


@pytest.mark.asyncio
async def test_login_preserves_anonymous_visit_state_without_new_visitor(api_client, app_with_overrides, monkeypatch):
    from app.api import site_analytics
    from app.db import db
    await api_client.post('/api/analytics/visit', json={'path': '/'})
    async def authenticated(**kwargs):
        return 42
    monkeypatch.setattr(site_analytics, 'require_hybrid_user_id', authenticated)
    await api_client.post('/api/analytics/visit', json={'path': '/wiki'})
    async with db.conn.execute('SELECT COUNT(DISTINCT visitor_id), COUNT(DISTINCT user_id), SUM(user_id IS NULL) FROM site_visits') as cursor:
        row = await cursor.fetchone()
    assert tuple(row) == (1, 1, 1)


@pytest.mark.asyncio
async def test_events_validate_deduplicate_and_do_not_accept_saved_click(api_client,monkeypatch):
    from app.api import site_analytics
    from app.db import db,get_or_create_user
    uid=await get_or_create_user(777123)
    async def authenticated(**kwargs):
        return uid
    monkeypatch.setattr(site_analytics,'require_hybrid_user_id',authenticated)
    body={'path':'/predictions','platform':'pwa','event':'prediction_view','season':2026,'round':14}
    for _ in range(3):
        assert (await api_client.post('/api/analytics/event',json=body)).status_code == 200
    assert (await (await db.conn.execute('SELECT COUNT(*) FROM product_events')).fetchone())[0] == 1
    assert (await api_client.post('/api/analytics/event',json={**body,'event':'prediction_saved'})).status_code == 422
    assert (await api_client.post('/api/analytics/event',json={**body,'path':'/predictions?name=secret'})).status_code == 422
    assert (await api_client.post('/api/analytics/event',json=body,headers={'sec-fetch-site':'cross-site'})).status_code == 403
