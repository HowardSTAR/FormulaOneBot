import gzip
import time

from app.services.oauth_stats import report
from urllib.parse import urlparse, parse_qs

import httpx
import pytest

from app.api import auth_api
from app.api.miniapp_api import web_app
from app.emailer import MockMailer
from app.services import social_login
from app.services.auth_service import AuthService
from app.services.login_region import foreign_ip


@pytest.fixture
def configured(tmp_path, monkeypatch, db_session):
    path = tmp_path / 'country.gz'
    with gzip.open(path, 'wt') as stream:
        stream.write('8.8.8.0,8.8.8.255,US\n77.88.8.0,77.88.8.255,RU\n2606:4700::,2606:4700::ffff,US\n')
    monkeypatch.setenv('AUTH_COUNTRY_DB', str(path))
    monkeypatch.setenv('PUBLIC_WEB_URL', 'https://test')
    for provider in social_login.ENDPOINTS:
        monkeypatch.setenv(f'OAUTH_{provider.upper()}_CLIENT_ID', 'client')
        monkeypatch.setenv(f'OAUTH_{provider.upper()}_CLIENT_SECRET', 'secret')
    service = AuthService(db_session, MockMailer(), pepper='test-social-entropy')
    monkeypatch.setattr(auth_api, 'get_auth_service', lambda: service)
    return service


def browser(ip):
    return httpx.AsyncClient(base_url='https://test', transport=httpx.ASGITransport(app=web_app, client=(ip, 80)))


@pytest.mark.asyncio
async def test_regions(configured):
    assert foreign_ip('2606:4700::10') and foreign_ip('::ffff:8.8.8.8')
    for ip in ['77.88.8.8', '127.0.0.1', '1.1.1.1', 'bad']:
        async with browser(ip) as client:
            client.headers.update({'X-Forwarded-For': '8.8.8.8', 'CF-IPCountry': 'US'})
            assert (await client.get('/api/auth/oauth/providers')).json()['providers'] == ['yandex', 'vk']
            assert (await client.post('/api/auth/oauth/google/start')).status_code == 403
            assert (await client.get('/api/auth/oauth/apple/callback')).status_code == 403
    async with browser('8.8.8.8') as client:
        assert (await client.get('/api/auth/oauth/providers')).json()['providers'] == list(social_login.ENDPOINTS)


@pytest.mark.asyncio
async def test_flow(configured, monkeypatch):
    calls = []

    async def exchange(provider, code, state, verifier, device):
        calls.append(provider)
        return '23456789'

    monkeypatch.setattr(social_login, 'exchange', exchange)
    ids = []
    for provider in [*social_login.ENDPOINTS, 'vk']:
        async with browser('8.8.8.8') as client:
            base = '/api/auth/oauth/' + provider
            result = await client.post(base + '/start')
            params = parse_qs(urlparse(result.json()['url']).query)
            assert ('code_challenge' in params) == (provider != 'apple')
            cookie = client.cookies['__Host-f1oauth']
            url = base + '/callback?code=abc&state='
            assert 'failed' in (await client.get(url + '0'*64)).headers['location']
            result = await client.get(url + params['state'][0])
            assert result.status_code == 303 and 'success' in result.headers['location']
            user = (await client.get('/api/auth/me')).json()
            assert user['email'] is None
            assert user['telegram_id'] == (23456789 if provider == 'telegram' else None)
            ids.append(user['id'])
            replay = await client.get(url + params['state'][0], headers={'Cookie': '__Host-f1oauth=' + cookie})
            assert 'failed' in replay.headers['location']
    assert len(set(ids)) == 5 and ids[1] == ids[-1] and len(calls) == 6


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', list(social_login.ENDPOINTS))
async def test_provider_exchange(provider, configured, monkeypatch):
    from hashlib import sha256
    import time
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    verifier = 'x' * 64
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update(kid='signer', alg='RS256')
    audience = 'client'

    def reply(request):
        if request.method == 'GET':
            if provider == 'yandex':
                assert request.headers['Authorization'] == 'OAuth access'
                return httpx.Response(200, json={'id': '123', 'client_id': audience})
            return httpx.Response(200, json={'keys': [jwk]})
        assert str(request.url) == social_login.ENDPOINTS[provider][1]
        params = parse_qs(request.content.decode())
        if provider != 'apple':
            assert params['code_verifier'] == [verifier]
        if provider == 'vk':
            assert params['device_id'] == ['device']
            return httpx.Response(200, json={'user_id': 123, 'state': 'state'})
        if provider == 'yandex':
            return httpx.Response(200, json={'access_token': 'access'})
        if provider == 'telegram':
            assert request.headers['Authorization'].startswith('Basic ')
        token = jwt.encode(dict(iss=social_login.OIDC[provider][0], aud=audience, sub='456', id=123,
                                exp=int(time.time()) + 120, iat=int(time.time()),
                                nonce=sha256(verifier.encode()).hexdigest()), key,
                           algorithm='RS256', headers={'kid': 'signer'})
        return httpx.Response(200, json={'id_token': token})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(reply), **kw))
    args = (provider, 'code', 'state', verifier, 'device')
    expected = '456' if provider in ('apple', 'google') else '123'
    assert await social_login.exchange(*args) == expected
    if provider != 'vk':
        audience = 'other'
        with pytest.raises((jwt.InvalidAudienceError, ValueError)):
            await social_login.exchange(*args)


@pytest.mark.asyncio
async def test_existing_users_migration(tmp_path):
    import aiosqlite
    from app.auth_schema import CREATE_USERS_SQL
    from app.migrations.social_login import install
    async with aiosqlite.connect(tmp_path / 'old.db') as conn:
        await conn.execute('PRAGMA foreign_keys=ON')
        await conn.execute(CREATE_USERS_SQL)
        await conn.execute('ALTER TABLE users ADD COLUMN extra TEXT')
        await conn.execute('CREATE TABLE child(owner INTEGER REFERENCES users(id) ON DELETE CASCADE)')
        await conn.execute("INSERT INTO users(id,email,extra) VALUES(7,'test@example.org','kept')")
        await conn.execute('INSERT INTO child VALUES(7)')
        await install(conn)
        await install(conn)
        assert await (await conn.execute('SELECT id,email,extra FROM users JOIN child ON id=owner')).fetchone() == (
            7, 'test@example.org', 'kept')
        assert await (await conn.execute('PRAGMA foreign_keys')).fetchone() == (1,)


def test_packaged_database_and_override(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('AUTH_COUNTRY_DB', raising=False)
    assert foreign_ip('8.8.8.8')
    assert foreign_ip('2001:4860:4860::8888')
    assert not foreign_ip('77.88.8.8')
    assert not foreign_ip('2a02:6b8::feed:0ff')
    monkeypatch.setenv('AUTH_COUNTRY_DB', str(tmp_path / 'missing.gz'))
    assert not foreign_ip('8.8.8.8')


def callback_url(provider, url):
    state = parse_qs(urlparse(url).query)['state'][0]
    return f'/api/auth/oauth/{provider}/callback?code=approved&state={state}'


async def fake_exchange(provider, code, state, verifier, device):
    return '987654321'


@pytest.mark.asyncio
async def test_link_email_multiple_methods_without_duplicate_or_session_swap(configured, monkeypatch):
    monkeypatch.setattr(social_login, 'exchange', fake_exchange)
    await configured.register('linked@example.org', 'Example passphrase 3210')
    account = await configured.verify_email('linked@example.org', str(configured.mailer.messages[-1]['code']))
    headers = {'X-CSRF-Token': account.csrf_token}
    async with browser('8.8.8.8') as client:
        client.cookies.set(auth_api.COOKIE_NAME, account.token)
        assert (await client.post('/api/auth/oauth/google/link')).status_code == 403
        for provider in ['yandex', 'google', 'telegram']:
            path = f'/api/auth/oauth/{provider}/link?source=settings'
            result = await client.post(path, headers=headers)
            assert result.status_code == 200 and not result.json()['external']
            callback = callback_url(provider, result.json()['url'])
            async with browser('8.8.8.8') as other:
                other.cookies.set('__Host-f1oauth', client.cookies['__Host-f1oauth'])
                assert (await other.get(callback)).headers['location'] == '/settings?link=failed'
            assert (await client.get(callback)).headers['location'] == '/settings?link=success'
            assert client.cookies[auth_api.COOKIE_NAME] == account.token
            assert (await client.post(path, headers=headers)).status_code == 409
            login = await configured.social_session(provider, '987654321', None, None)
            assert login.user['id'] == account.user['id']
        stats = await report(configured.database.conn, 0, time.time())
        assert stats['linked'] == stats['settings'] == 1
        assert sum(item['linked_settings'] for item in stats['items']) == 3
        assert sum(item['settings'] for item in stats['items']) == 3
        methods = (await client.get('/api/auth/oauth/methods')).json()
        assert set(methods['connected']) == {'google', 'yandex', 'telegram'}
        assert methods['email'] and methods['verified']
    async with browser('77.88.8.8') as client:
        client.cookies.set(auth_api.COOKIE_NAME, account.token)
        assert (await client.get('/api/auth/oauth/methods')).json()['connected'] == ['yandex']
        assert (await client.post('/api/auth/oauth/google/link', headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_account_conflict_does_not_transfer_login(configured, monkeypatch):
    monkeypatch.setattr(social_login, 'exchange', fake_exchange)
    original = await configured.social_session('google', '987654321', None, None)
    other = await configured.social_session('yandex', '987654321', None, None)
    async with browser('8.8.8.8') as client:
        client.cookies.set(auth_api.COOKIE_NAME, other.token)
        result = await client.post('/api/auth/oauth/google/link', headers={'X-CSRF-Token': other.csrf_token})
        callback = callback_url('google', result.json()['url'])
        assert (await client.get(callback)).headers['location'] == '/settings?link=conflict'
        assert (await client.get('/api/auth/me')).json()['id'] == other.user['id']
        assert (await configured.social_session('google', '987654321', None, None)).user == original.user


@pytest.mark.asyncio
async def test_mini_app_pairing_external_browser(configured, monkeypatch):
    import re
    from app.services.account_link_service import AccountLinkService, LinkConflict
    monkeypatch.setattr(social_login, 'exchange', fake_exchange)
    first = await configured.social_session('telegram', '12345678', None, None)
    second = await configured.social_session('telegram', '12345679', None, None)

    async def verify(data):
        return {'first': 12345678, 'second': 12345679}[data]

    async def lookup(tid):
        return (first if tid == 12345678 else second).user['id']

    monkeypatch.setattr(auth_api, 'get_telegram_user_id', verify)
    monkeypatch.setattr(auth_api, 'get_or_create_user', lookup)
    async with browser('8.8.8.8') as mini, browser('8.8.8.8') as external:
        mini.headers['X-Telegram-Init-Data'] = 'first'
        mini.cookies.set(auth_api.COOKIE_NAME, second.token)
        response = await mini.post('/api/auth/oauth/google/link?source=settings')
        assert response.json()['external']
        assert (await mini.get('/api/auth/oauth/methods')).json()['pending'] == 'google'
        jump = await external.get(response.json()['url'])
        callback = callback_url('google', jump.headers['location'])
        page = await external.get(callback)
        code = re.search(r'<strong>([0-9]{8})</strong>', page.text)[1]
        assert auth_api.COOKIE_NAME not in external.cookies
        assert (await external.get(response.json()['url'])).status_code == 403
        path = '/api/auth/oauth/google/confirm'
        assert (await mini.post(path, json={'code': code}, headers={'X-Telegram-Init-Data': 'second'})).status_code == 400
        stats = await report(configured.database.conn, 0, time.time())
        assert stats['linked'] == 0
        assert next(i for i in stats['items'] if i['provider'] == 'google')['settings'] == 1
        assert (await mini.post(path, json={'code': code})).status_code == 200
        assert (await report(configured.database.conn, 0, time.time()))['settings'] == 1
        assert (await mini.post(path, json={'code': code})).status_code == 400
        assert (await mini.get('/api/auth/oauth/methods')).json()['pending'] is None
        assert (await configured.social_session('google', '987654321', None, None)).user['id'] == first.user['id']
        other = await configured.social_session('yandex', '987654321', None, None)
        with pytest.raises(LinkConflict):
            await AccountLinkService(configured.database).merge_accounts(other.user['id'], 12345678, 'keep_web')


@pytest.mark.asyncio
async def test_unverified_email_and_revoked_session_cannot_link(configured, monkeypatch):
    monkeypatch.setattr(social_login, 'exchange', fake_exchange)
    signup = await configured.register('unverified@example.org', 'Example passphrase 3210')
    async with browser('8.8.8.8') as client:
        client.cookies.set(auth_api.COOKIE_NAME, signup['access_token'])
        path = '/api/auth/oauth/google/link'
        assert (await client.post(path, headers={'X-CSRF-Token': signup['csrf_token']})).status_code == 403
        user = await configured.verify_email('unverified@example.org', str(configured.mailer.messages[-1]['code']))
        client.cookies.set(auth_api.COOKIE_NAME, user.token)
        result = await client.post(path, headers={'X-CSRF-Token': user.csrf_token})
        callback = callback_url('google', result.json()['url'])
        await configured.logout(user.token)
        assert (await client.get(callback)).headers['location'] == '/settings?link=failed'
        assert (await configured.social_session('google', '987654321', None, None)).user['id'] != user.user['id']


@pytest.mark.asyncio
async def test_pairing_expires_and_new_attempt_replaces_previous(configured):
    from app.services import social_links
    from app.services.auth_service import InvalidCredentials
    uid = (await configured.social_session('telegram', '767676', None, None)).user['id']
    old = await social_links.begin_pairing(configured, uid, 'google')
    current = await social_links.begin_pairing(configured, uid, 'yandex')
    assert not await social_links.pairing_valid(configured, 'google', old)
    code = await social_links.issue_code(configured, 'yandex', current, '82145')
    async with configured.database.transaction() as conn:
        await conn.execute('UPDATE oauth_pairings SET expires=0 WHERE user_id=?', (uid,))
    with pytest.raises(InvalidCredentials):
        await social_links.confirm_pairing(configured, uid, 'yandex', code)


@pytest.mark.asyncio
async def test_auth_request_totals_are_anonymous_and_independent_of_optional_analytics(configured, monkeypatch):
    monkeypatch.setattr(social_login, 'exchange', fake_exchange)
    monkeypatch.setenv('ANALYTICS_ENABLED', 'true')
    async with browser('8.8.8.8') as client:
        path = '/api/auth/oauth/yandex/start'
        await client.post(path)
        client.cookies.set('f1hub_stats', 'v1-yes')
        await client.post(path + '?source=register')
        for source in ['login', 'register']:
            result = await client.post(path + '?source=' + source)
            callback = callback_url('yandex', result.json()['url'])
            assert 'success' in (await client.get(callback)).headers['location']
        client.cookies.set('f1hub_stats', 'v1-no')
        monkeypatch.setenv('ANALYTICS_ENABLED', 'false')
        result = await client.post(path)
        assert 'success' in (await client.get(callback_url('yandex', result.json()['url']))).headers['location']
    stats = await report(configured.database.conn, 0, time.time())
    item = next(i for i in stats['items'] if i['provider'] == 'yandex')
    assert item['login'] == 3 and item['register'] == 2
    assert item['registrations'] == 1 and item['returning'] == 2
    assert stats['linked'] == 0
    future = await report(configured.database.conn, time.time() + 301, time.time() + 610)
    assert not any(i['login'] or i['registrations'] for i in future['items'])


@pytest.mark.asyncio
async def test_auth_request_totals_keep_legacy_counts_and_exclude_denied_providers(configured, monkeypatch):
    monkeypatch.setenv('ANALYTICS_ENABLED', 'false')
    now = time.time()
    async with configured.database.transaction() as conn:
        await conn.execute("INSERT INTO oauth_counts VALUES(?,?,?,?)", (int(now) - 60, 'google', 'login', 4))
    async with browser('8.8.8.8') as client:
        for provider in ['yandex', 'google', 'telegram']:
            assert (await client.post(f'/api/auth/oauth/{provider}/start')).status_code == 200
    async with browser('77.88.8.8') as client:
        assert (await client.post('/api/auth/oauth/google/start')).status_code == 403
    stats = await report(configured.database.conn, 0, time.time())
    rows = {item['provider']: item for item in stats['items']}
    assert rows['google']['login'] == 5
    assert rows['yandex']['login'] == rows['telegram']['login'] == 1
    assert not any(item['registrations'] or item['linked_settings'] for item in rows.values())
    async with configured.database.conn.execute("SELECT * FROM oauth_request_totals") as cursor:
        assert [x[0] for x in cursor.description] == ['bucket', 'provider', 'action', 'n']
        assert sum(row['n'] for row in await cursor.fetchall()) == 3
