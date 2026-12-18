"""Add sign-in methods to the current account without creating or merging users."""
from datetime import timedelta
import secrets
import time

from app.services import oauth_stats
from app.services.activity_service import is_primary_admin
from app.services.auth_service import AuthError, InvalidCredentials, iso, utc_now


class IdentityConflict(AuthError):
    pass


async def _account(conn, uid):
    row = await (await conn.execute(
        'SELECT * FROM users WHERE id=? AND archived_at IS NULL', (uid,)
    )).fetchone()
    if not row:
        raise InvalidCredentials()
    return row


async def methods(service, uid, available):
    conn = await service._conn()
    user = await _account(conn, uid)
    linked = {row[0] for row in await (await conn.execute(
        'SELECT provider FROM oauth_identities WHERE user_id=?', (uid,)
    )).fetchall()}
    if user['oauth_key']:
        linked.add(user['oauth_key'].split(':', 1)[0])
    if user['telegram_id']:
        linked.add('telegram')
    pending = await (await conn.execute(
        'SELECT provider FROM oauth_pairings WHERE user_id=? AND expires>?', (uid, int(time.time()))
    )).fetchone()
    return dict(providers=available, connected=[p for p in available if p in linked],
                email=bool(user['email']), verified=bool(user['email_verified']),
                telegram=bool(user['telegram_id']),
                pending=pending[0] if pending and pending[0] in available else None)


async def _attach(conn, uid, provider, key):
    user = await _account(conn, uid)
    if user['email'] and not user['email_verified']:
        raise InvalidCredentials()
    if provider == 'telegram':
        tid = int(key)
        if user['role'] != 'user' or is_primary_admin(user['email'], tid) or user['telegram_id']:
            raise IdentityConflict()
        if await (await conn.execute('SELECT 1 FROM users WHERE telegram_id=?', (tid,))).fetchone():
            raise IdentityConflict()
        await conn.execute('UPDATE users SET telegram_id=?, updated_at=? WHERE id=?', (tid, iso(utc_now()), uid))
        return
    if (user['oauth_key'] or '').startswith(provider + ':') or await (await conn.execute(
        """SELECT 1 FROM users WHERE oauth_key=?
           UNION ALL SELECT 1 FROM oauth_identities WHERE oauth_key=? OR (user_id=? AND provider=?)""",
        (key, key, uid, provider),
    )).fetchone():
        raise IdentityConflict()
    await conn.execute('INSERT INTO oauth_identities(user_id,provider,oauth_key) VALUES(?,?,?)',
                       (uid, provider, key))


async def attach_web(service, raw_token, provider, subject, source='account'):
    session = await service.authenticate_session(raw_token)
    key = subject if provider == 'telegram' else provider + ':' + service._token_hash(subject)
    async with service.database.transaction() as conn:
        if not await (await conn.execute(
            """SELECT 1 FROM auth_sessions WHERE token_hash=? AND user_id=?
               AND revoked_at IS NULL AND expires_at>?""",
            (session['session_token_hash'], session['id'], iso(utc_now())),
        )).fetchone():
            raise InvalidCredentials()
        await _attach(conn, session['id'], provider, key)
        await oauth_stats.connected(conn, session['id'], provider, source)


async def begin_pairing(service, uid, provider, source='account'):
    # The browser opened from Telegram does not have the Mini App's credentials.
    ticket = secrets.token_urlsafe(32)
    async with service.database.transaction() as conn:
        user = await _account(conn, uid)
        if not user['telegram_id'] or provider == 'telegram':
            raise InvalidCredentials()
        await conn.execute('DELETE FROM oauth_pairings WHERE user_id=?', (uid,))
        await conn.execute(
            'INSERT INTO oauth_pairings(user_id,provider,ticket_hash,expires,source) VALUES(?,?,?,?,?)',
            (uid, provider, service._token_hash(ticket), int(time.time()) + 600, source),
        )
    return ticket


async def pairing_valid(service, provider, ticket):
    conn = await service._conn()
    return await (await conn.execute(
        'SELECT 1 FROM oauth_pairings WHERE provider=? AND ticket_hash=? AND expires>? AND code_hash IS NULL',
        (provider, service._token_hash(ticket), int(time.time())),
    )).fetchone()


async def issue_code(service, provider, ticket, subject):
    code = f'{secrets.randbelow(10**8):08d}'
    async with service.database.transaction() as conn:
        cursor = await conn.execute(
            """UPDATE oauth_pairings SET oauth_key=?, code_hash=?
               WHERE ticket_hash=? AND provider=? AND expires>? AND code_hash IS NULL""",
            (provider + ':' + service._token_hash(subject), service._hmac('pairing', code),
             service._token_hash(ticket), provider, int(time.time())),
        )
        if cursor.rowcount != 1:
            raise InvalidCredentials()
    return code


async def confirm_pairing(service, uid, provider, code):
    await service.reserve_attempt('oauth-pair', str(uid), 8, timedelta(minutes=10))
    async with service.database.transaction() as conn:
        row = await (await conn.execute(
            """SELECT oauth_key,source FROM oauth_pairings WHERE user_id=? AND provider=?
               AND code_hash=? AND expires>?""",
            (uid, provider, service._hmac('pairing', code), int(time.time())),
        )).fetchone()
        if not row:
            raise InvalidCredentials()
        await _attach(conn, uid, provider, row[0])
        await oauth_stats.connected(conn, uid, provider, row[1])
        await conn.execute('DELETE FROM oauth_pairings WHERE user_id=?', (uid,))
