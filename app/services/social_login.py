"""Authorization code clients. No provider emails, access or refresh tokens are stored."""
from base64 import urlsafe_b64encode
from hashlib import sha256
import os
from urllib.parse import urlencode

import httpx
import jwt

from app.security import url_origin

ENDPOINTS = {
    'yandex': ('https://oauth.yandex.ru/authorize', 'https://oauth.yandex.ru/token', 'login:info'),
    'vk': ('https://id.vk.ru/authorize', 'https://id.vk.ru/oauth2/auth', ''),
    'telegram': ('https://oauth.telegram.org/auth', 'https://oauth.telegram.org/token', 'openid profile'),
    'apple': ('https://appleid.apple.com/auth/authorize', 'https://appleid.apple.com/auth/token', ''),
    'google': ('https://accounts.google.com/o/oauth2/v2/auth', 'https://oauth2.googleapis.com/token', 'openid'),
}
OIDC = {
    'google': ('https://accounts.google.com', 'https://www.googleapis.com/oauth2/v3/certs'),
    'apple': ('https://appleid.apple.com', 'https://appleid.apple.com/auth/keys'),
    'telegram': ('https://oauth.telegram.org', 'https://oauth.telegram.org/.well-known/jwks.json'),
}


def credentials(provider):
    prefix = 'OAUTH_' + provider.upper()
    return os.getenv(prefix + '_CLIENT_ID', '').strip(), os.getenv(prefix + '_CLIENT_SECRET', '').strip()


def origin():
    return url_origin(os.getenv('PUBLIC_WEB_URL', '')) or ''


def enabled(foreign):
    if not origin().startswith('https://'):
        return []
    result = []
    for provider in ENDPOINTS:
        client, secret = credentials(provider)
        if client and (secret or provider == 'vk') and (foreign or provider in ('yandex', 'vk')):
            result.append(provider)
    return result


def callback(provider):
    return f'{origin()}/api/auth/oauth/{provider}/callback'


def authorization_url(provider, state, verifier):
    endpoint, _, scope = ENDPOINTS[provider]
    params = dict(client_id=credentials(provider)[0], redirect_uri=callback(provider),
                  response_type='code', state=state)
    if scope:
        params['scope'] = scope
    if provider != 'apple':
        params.update(code_challenge_method='S256', code_challenge=urlsafe_b64encode(
            sha256(verifier.encode()).digest()).decode().rstrip('='))
    if provider in ('google', 'apple'):
        params['nonce'] = sha256(verifier.encode()).hexdigest()
    return endpoint + '?' + urlencode(params)


async def _claims(http, provider, token, client, verifier):
    issuer, keys_url = OIDC[provider]
    header = jwt.get_unverified_header(token)
    keys = (await http.get(keys_url)).raise_for_status().json()['keys']
    allowed = ['RS256', 'ES256', 'EdDSA', 'ES256K'] if provider == 'telegram' else ['RS256']
    for item in keys:
        if item.get('kid') != header['kid'] or item.get('use', 'sig') != 'sig':
            continue
        key = jwt.PyJWK.from_dict(item)
        if key.algorithm_name not in allowed or key.algorithm_name != header['alg']:
            continue
        claims = jwt.decode(token, key.key, algorithms=[key.algorithm_name], audience=client,
                            issuer=issuer, options={'require': ['sub', 'iat', 'exp']})
        if claims.get('azp', client) != client:
            raise ValueError('Wrong authorized party')
        if provider != 'telegram' and claims.get('nonce') != sha256(verifier.encode()).hexdigest():
            raise ValueError('Wrong nonce')
        return claims
    raise ValueError('Unknown signing key')


async def exchange(provider, code, state, verifier, device):
    client, secret = credentials(provider)
    data = dict(client_id=client, code=code, grant_type='authorization_code', redirect_uri=callback(provider))
    if provider != 'apple':
        data['code_verifier'] = verifier
    auth = None
    if provider == 'vk':
        if not device:
            raise ValueError('Missing device')
        data.update(device_id=device, state=state)
    elif provider == 'telegram':
        auth = (client, secret)
    else:
        data['client_secret'] = secret
    async with httpx.AsyncClient(timeout=8) as http:
        tokens = (await http.post(ENDPOINTS[provider][1], data=data, auth=auth)).raise_for_status().json()
        if provider == 'yandex':
            profile = (await http.get('https://login.yandex.ru/info?format=json',
                headers={'Authorization': 'OAuth ' + tokens['access_token']})).raise_for_status().json()
            if str(profile['client_id']) != client:
                raise ValueError('Wrong client')
            subject = profile['id']
        elif provider == 'vk':
            if tokens.get('state', state) != state:
                raise ValueError('Wrong state')
            subject = tokens['user_id']
        else:
            claims = await _claims(http, provider, tokens['id_token'], client, verifier)
            subject = claims['id'] if provider == 'telegram' else claims['sub']
    if type(subject) not in (str, int) or not str(subject).strip() or len(str(subject)) > 255:
        raise ValueError('Invalid subject')
    if provider in ('vk', 'telegram', 'yandex') and not 0 < int(subject) < 2**63:
        raise ValueError('Invalid user ID')
    return str(subject)
