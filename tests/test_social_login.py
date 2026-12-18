import gzip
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
