"""Privacy defaults must hold even when a deployment still has analytics keys."""
import uuid
from unittest.mock import AsyncMock

import pytest

from app.db import db
from app.services import posthog_bridge


@pytest.mark.asyncio
async def test_disabled_analytics_never_records_or_sets_tracking_cookie(api_client, monkeypatch):
    monkeypatch.delenv('ANALYTICS_ENABLED', raising=False)
    visitor = str(uuid.uuid4())
    api_client.cookies.set('turbotears_visitor', visitor)
    for path, body in (
        ('visit', {'path': '/'}),
        ('event', {'path': '/', 'event': 'click', 'event_id': str(uuid.uuid4())}),
        ('notification-entry', {'path': '/', 'token': 'a' * 32, 'event_id': str(uuid.uuid4())}),
    ):
        response = await api_client.post('/api/analytics/' + path, json=body)
        assert response.status_code == 200
        assert 'Max-Age=0' in response.headers['set-cookie']
        assert 'no-store' in response.headers['cache-control']
    for table in ('site_visits', 'product_events', 'ui_events', 'notification_button_events'):
        assert (await (await db.conn.execute(f'SELECT COUNT(*) FROM {table}')).fetchone())[0] == 0


@pytest.mark.asyncio
async def test_posthog_requires_both_switches_and_does_not_flush_old_events(db_session, monkeypatch):
    monkeypatch.setenv('POSTHOG_HOST', 'https://eu.i.posthog.com')
    monkeypatch.setenv('POSTHOG_PROJECT_KEY', 'test-key')
    monkeypatch.setenv('ANALYTICS_ENABLED', 'true')
    monkeypatch.delenv('POSTHOG_ENABLED', raising=False)
    await posthog_bridge.enqueue(db_session.conn, 'new', str(uuid.uuid4()), None, 'click', {})
    assert (await (await db_session.conn.execute('SELECT COUNT(*) FROM posthog_outbox')).fetchone())[0] == 0
    import time
    await db_session.conn.execute('INSERT INTO posthog_outbox(event_id,payload,created) VALUES(?,?,?)',
                                  ('old', '{}', time.time()))
    await db_session.conn.commit()
    session = AsyncMock()
    await posthog_bridge._flush(db_session, session)
    session.post.assert_not_called()
    assert not (await posthog_bridge.status(db_session.conn))['configured']


@pytest.mark.asyncio
@pytest.mark.sqlite
async def test_upgrade_preserves_legacy_shares_without_granting_publication(db_session):
    from app.migrations import migrate
    from app.services import engagement
    token = 'a' * 32
    await db_session.conn.execute('''INSERT INTO engagement_shares
        (token,kind,payload,target,created,expires) VALUES (?,'prediction','{}','/',0,9999999999)''', (token,))
    await db_session.conn.execute('DROP TABLE engagement_share_consents')
    await db_session.conn.execute('DELETE FROM schema_migrations WHERE version=8')
    await db_session.conn.commit()
    await migrate(db_session)
    assert (await (await db_session.conn.execute('SELECT COUNT(*) FROM engagement_shares')).fetchone())[0] == 1
    assert (await (await db_session.conn.execute('SELECT COUNT(*) FROM engagement_share_consents')).fetchone())[0] == 0
    # Use the isolated store rather than the application singleton.
    from unittest.mock import patch
    with patch.object(engagement, 'db', db_session):
        with pytest.raises(ValueError, match='подтверждения'):
            await engagement.row(token)


@pytest.mark.asyncio
async def test_runtime_analytics_config_is_private_and_does_not_create_visitors(api_client, monkeypatch):
    monkeypatch.setenv("POSTHOG_PROJECT_KEY", "not-public")
    monkeypatch.setenv("POSTHOG_ENABLED", "true")
    for value, expected in (("", False), ("true", True), ("false", False)):
        monkeypatch.setenv("ANALYTICS_ENABLED", value)
        if not expected:
            api_client.cookies.set("turbotears_visitor", str(uuid.uuid4()))
        response = await api_client.get("/api/analytics/config")
        assert response.json() == {"enabled": expected}
        assert "no-store" in response.headers["cache-control"]
        if expected:
            assert "Max-Age=31536000" not in response.headers.get("set-cookie", "")
        else:
            assert "Max-Age=0" in response.headers["set-cookie"]


@pytest.mark.asyncio
async def test_tracking_requires_positive_browser_choice_even_with_project_configured(api_client, monkeypatch):
    for name in ('ANALYTICS_ENABLED', 'POSTHOG_ENABLED'):
        monkeypatch.setenv(name, 'true')
    monkeypatch.setenv('POSTHOG_HOST', 'https://example.test')
    monkeypatch.setenv('POSTHOG_PROJECT_KEY', 'fixture')
    for choice, count in (('', 0), ('v1-no', 0), ('v1-yes', 1), ('v1-no', 1)):
        api_client.cookies.set('f1hub_stats', choice)
        event = {'event': 'screen_view', 'path': '/season', 'event_id': str(uuid.uuid4())}
        response = await api_client.post('/api/analytics/event', json=event)
        assert response.status_code == 200
        assert ('turbotears_visitor' in api_client.cookies) == (choice == 'v1-yes')
        for table in ('ui_events', 'posthog_outbox', 'site_visits'):
            assert (await (await db.conn.execute(f'SELECT COUNT(*) FROM {table}')).fetchone())[0] == count
