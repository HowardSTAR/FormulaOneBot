"""Email/password authentication backed by SQLite opaque sessions."""

from __future__ import annotations

import asyncio
import aiosqlite
import hashlib
import hmac
import math
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from app.db import Database
from app.team_identity import favorite_team_name
from app import passwords
from app.security import auth_secret, is_production, url_origin
from app.emailer import EmailDeliveryError, VerificationMailer
from app.services.activity_service import is_primary_admin
from app.services import profile_avatar, oauth_stats

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class AuthError(RuntimeError):
    code = "auth_error"


class InvalidCredentials(AuthError):
    code = "invalid_credentials"


class EmailAlreadyRegistered(AuthError):
    code = "email_already_registered"


class EmailNotVerified(AuthError):
    code = "email_not_verified"


class InvalidVerificationCode(AuthError):
    code = "invalid_verification_code"


class VerificationCodeExpired(AuthError):
    code = "verification_code_expired"


class RateLimitExceeded(AuthError):
    code = "rate_limit_exceeded"

    def __init__(self, message: str, *, retry_after: int | None = None, scope: str = "account"):
        self.retry_after = retry_after
        self.scope = scope
        super().__init__(message)


class VerificationResendCooldown(RateLimitExceeded):
    code = "verification_resend_cooldown"

    def __init__(self, retry_after: int):
        super().__init__(f"Повторное письмо можно запросить через {retry_after} сек.", retry_after=retry_after)


class InvalidInput(AuthError):
    code = "invalid_input"


class InvalidResetToken(AuthError):
    code = "invalid_reset_token"


class PasswordResetExpired(AuthError):
    code = "password_reset_expired"


@dataclass(frozen=True)
class AuthenticatedSession:
    token: str
    csrf_token: str
    expires_at: str
    user: dict[str, Any]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 254 or not EMAIL_RE.fullmatch(value):
        raise InvalidInput("Введите корректный адрес электронной почты")
    local, domain = value.rsplit("@", 1)
    if len(local) > 64 or not local or not domain:
        raise InvalidInput("Введите корректный адрес электронной почты")
    return value


def validate_password(password: str) -> None:
    error = passwords.password_policy_error(password)
    if error:
        raise InvalidInput(error)


class AuthService:
    verification_ttl = timedelta(minutes=10)
    verification_resend_interval = timedelta(minutes=1)
    password_reset_ttl = timedelta(minutes=30)
    session_ttl = timedelta(days=30)
    session_idle_ttl = timedelta(days=7)

    def __init__(self, database: Database, mailer: VerificationMailer, pepper: str | None = None):
        self.database = database
        self.mailer = mailer
        self._pepper = auth_secret(pepper)
        self._password_slots = asyncio.Semaphore(2)

    async def _conn(self):
        if not self.database.conn:
            await self.database.connect()
        return self.database.conn

    def _hmac(self, namespace: str, value: str) -> str:
        return hmac.new(self._pepper, f"{namespace}:{value}".encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _public_user(row: Any) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "email": row["email"],
            "telegram_id": row["telegram_id"],
            "email_verified": bool(row["email_verified"]),
            "role": row["role"],
            "display_name": row["display_name"],
            "telegram_username": row["telegram_username"],
            "created_at": row["created_at"],
        }

    @staticmethod
    async def _promote_primary_admin_locked(conn, user_id: int) -> None:
        async with conn.execute(
            "SELECT email, email_verified, telegram_id, role FROM users WHERE id = ?",
            (int(user_id),),
        ) as cursor:
            row = await cursor.fetchone()
        if row and row["role"] != "superadmin" and is_primary_admin(
            row["email"] if row["email_verified"] else None, row["telegram_id"]
        ):
            await conn.execute(
                "UPDATE users SET role = 'superadmin', updated_at = ? WHERE id = ?",
                (iso(utc_now()), int(user_id)),
            )

    async def _hash_password(self, password: str) -> str:
        validate_password(password)
        return await self._password_work(passwords.HASHER.hash, password)

    async def _verify_password(self, password: str, password_hash: str) -> bool:
        return await self._password_work(passwords.verify_password, password, password_hash)

    async def _password_work(self, function, *args):
        # Bound memory to two 64 MiB jobs per service/process. Cancellation of
        # an HTTP request does not stop its native thread: release only when
        # that thread finishes, so disconnects cannot bypass the bound.
        try:
            await asyncio.wait_for(self._password_slots.acquire(), timeout=2)
        except TimeoutError as exc:
            raise RateLimitExceeded("Сервис занят. Повторите попытку позже", retry_after=2, scope="global") from exc
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        task.add_done_callback(lambda _: self._password_slots.release())
        return await asyncio.shield(task)

    async def reserve_attempt(self, action: str, identifier: str, limit: int, window: timedelta) -> None:
        """Persist attempts before expensive work, including failed operations."""
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                await self._consume_rate_limit(conn, action, identifier, limit, window)
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

    async def _consume_rate_limit(
        self, conn, action: str, identifier: str, max_attempts: int, window: timedelta
    ) -> None:
        key = self._hmac("rate-limit", identifier)
        now = utc_now()
        async with conn.execute(
            "SELECT attempts, window_expires_at FROM auth_rate_limits WHERE action = ? AND identifier_hash = ?",
            (action, key),
        ) as cursor:
            row = await cursor.fetchone()
        if row and datetime.fromisoformat(row["window_expires_at"]) > now:
            if int(row["attempts"]) >= max_attempts:
                remaining = max(1, math.ceil((datetime.fromisoformat(row["window_expires_at"]) - now).total_seconds()))
                raise RateLimitExceeded("Слишком много попыток. Повторите позже", retry_after=remaining,
                                        scope="ip" if "ip" in action else "account")
            await conn.execute(
                "UPDATE auth_rate_limits SET attempts = attempts + 1 WHERE action = ? AND identifier_hash = ?",
                (action, key),
            )
        else:
            await conn.execute(
                """
                INSERT INTO auth_rate_limits(action, identifier_hash, attempts, window_expires_at)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(action, identifier_hash) DO UPDATE SET
                    attempts = 1, window_expires_at = excluded.window_expires_at
                """,
                (action, key, iso(now + window)),
            )

    async def _clear_rate_limit(self, conn, action: str, identifier: str) -> None:
        await conn.execute(
            "DELETE FROM auth_rate_limits WHERE action = ? AND identifier_hash = ?",
            (action, self._hmac("rate-limit", identifier)),
        )

    async def _record_login_failure(self, email: str) -> None:
        key = self._hmac("rate-limit", email)
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                row = await (await conn.execute(
                    "SELECT attempts,window_expires_at FROM auth_rate_limits WHERE action='login' AND identifier_hash=?",
                    (key,),
                )).fetchone()
                now = utc_now()
                remaining = None
                if row and int(row["attempts"]) >= 8 and datetime.fromisoformat(row["window_expires_at"]) > now:
                    deadline = datetime.fromisoformat(row["window_expires_at"])
                    # Ninth is a blocked-state marker, not another password
                    # check. Start a full cooldown on the eighth failure once;
                    # parallel failures and blocked requests cannot extend it.
                    if int(row["attempts"]) == 8:
                        deadline = now + timedelta(minutes=15)
                        await conn.execute(
                            "UPDATE auth_rate_limits SET attempts=9,window_expires_at=? WHERE action='login' AND identifier_hash=?",
                            (iso(deadline), key),
                        )
                    remaining = max(1, math.ceil((deadline-now).total_seconds()))
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        if remaining:
            raise RateLimitExceeded("Слишком много неверных попыток. Вход временно заблокирован", retry_after=remaining)

    async def verification_status(self, user_id: int) -> dict[str, int]:
        conn = await self._conn()
        row = await (await conn.execute(
            "SELECT window_expires_at FROM auth_rate_limits WHERE action = ? AND identifier_hash = ?",
            ("verification-resend-cooldown", self._hmac("rate-limit", str(user_id))),
        )).fetchone()
        remaining = max(0, math.ceil((datetime.fromisoformat(row["window_expires_at"]) - utc_now()).total_seconds())) if row else 0
        return {"retry_after": remaining}

    async def _reserve_verification_send(self, conn, user_id: int) -> None:
        status = await self.verification_status(user_id)
        if status["retry_after"]:
            raise VerificationResendCooldown(status["retry_after"])
        await self._consume_rate_limit(
            conn, "verification-resend-cooldown", str(user_id), 1, self.verification_resend_interval
        )

    async def register(
        self, email: str, password: str, *, display_name: str | None = None,
        avatar: dict[str, str] | None = None,
        favorite_drivers: list[str] | None = None, favorite_teams: list[str] | None = None,
        user_agent: str | None = None, ip_address: str | None = None,
    ) -> dict[str, Any]:
        normalized = normalize_email(email)
        name = " ".join((display_name or "").split())
        if display_name is not None and (not 2 <= len(name) <= 32 or any(ord(c) < 32 for c in name)):
            raise InvalidInput("Ник должен содержать от 2 до 32 символов")
        try:
            portrait = profile_avatar.validate(avatar or profile_avatar.DEFAULT)
        except ValueError as exc:
            raise InvalidInput(str(exc)) from exc
        drivers = list(dict.fromkeys(favorite_drivers or []))
        teams = list(dict.fromkeys(favorite_team_name(name) for name in (favorite_teams or [])))
        if len(drivers) > 30 or any(not re.fullmatch(r"[A-Z0-9]{2,4}", d) for d in drivers):
            raise InvalidInput("Некорректный список избранных пилотов")
        if len(teams) > 20 or any(not t.strip() or t != t.strip() or len(t) > 100 for t in teams):
            raise InvalidInput("Некорректный список избранных команд")
        validate_password(password)
        await self.reserve_attempt("register", normalized, 4, timedelta(hours=1))
        password_hash = await self._hash_password(password)
        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = self._hmac("email-code", f"{normalized}:{code}")
        expires_at = utc_now() + self.verification_ttl
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute("SELECT * FROM users WHERE email = ?", (normalized,)) as cursor:
                    existing = await cursor.fetchone()
                if existing:
                    raise EmailAlreadyRegistered("Этот email уже зарегистрирован. Войдите в аккаунт.")
                cursor = await conn.execute(
                    "INSERT INTO users(email, password_hash, email_verified, display_name, reminder_sessions, notification_topics, notification_channel) VALUES (?, ?, 0, ?, 0, 0, 'inbox')",
                    (normalized, password_hash, name or None),
                )
                user_id = int(cursor.lastrowid)
                await self._reserve_verification_send(conn, user_id)
                if name:
                    await conn.execute(
                        "INSERT INTO prediction_profiles(user_id, display_name) VALUES (?, ?)",
                        (user_id, name),
                    )
                await conn.execute(
                    "INSERT INTO user_profile_avatars(user_id, helmet, suit, background) VALUES (?, ?, ?, ?)",
                    (user_id, portrait['helmet'], portrait['suit'], portrait['background']),
                )
                await conn.executemany(
                    "INSERT INTO favorite_drivers(user_id, driver_code) VALUES (?, ?)",
                    [(user_id, d) for d in drivers],
                )
                await conn.executemany(
                    "INSERT INTO favorite_teams(user_id, constructor_name) VALUES (?, ?)",
                    [(user_id, t) for t in teams],
                )
                await conn.execute(
                    "UPDATE verification_codes SET consumed_at = ? WHERE email = ? AND consumed_at IS NULL",
                    (iso(utc_now()), normalized),
                )
                await conn.execute(
                    "INSERT INTO verification_codes(user_id, email, code_hash, expires_at) VALUES (?, ?, ?, ?)",
                    (user_id, normalized, code_hash, iso(expires_at)),
                )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        # The profile is usable even if mail delivery is temporarily unavailable.
        email_sent = True
        try:
            await self.mailer.send_verification_code(
                normalized, code, int(self.verification_ttl.total_seconds() // 60)
            )
        except EmailDeliveryError:
            email_sent = False
            async with self.database.writer() as conn:
                await conn.execute(
                    "DELETE FROM verification_codes WHERE email = ? AND code_hash = ?",
                    (normalized, code_hash),
                )
                await self._clear_rate_limit(conn, "verification-resend-cooldown", str(user_id))
                await conn.commit()
        async with self.database.writer() as conn:
            try:
                session = await self._create_session_locked(conn, user_id, user_agent, ip_address)
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        return {
            "email": normalized, "verification_expires_at": iso(expires_at), "email_sent": email_sent,
            "access_token": session.token, "token_type": "bearer", "csrf_token": session.csrf_token,
            "expires_at": session.expires_at, "user": session.user,
        }

    async def resend_verification(self, user_id: int) -> dict[str, Any]:
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                user = await (await conn.execute(
                    "SELECT email, email_verified FROM users WHERE id = ? AND archived_at IS NULL", (user_id,)
                )).fetchone()
                if not user or not user["email"] or user["email_verified"]:
                    raise InvalidInput("Email не требует подтверждения")
                email = user["email"]
                await self._reserve_verification_send(conn, user_id)
                await self._consume_rate_limit(conn, "resend-verification", str(user_id), 4, timedelta(hours=1))
                await conn.commit()
            except RateLimitExceeded:
                await conn.commit()
                raise
            except Exception:
                await conn.rollback()
                raise

        # Mail delivery must not hold the shared SQLite write lock. A failure
        # leaves the previous code usable and still counts toward the send limit.
        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = self._hmac("email-code", f"{email}:{code}")
        expires_at = utc_now() + self.verification_ttl
        await self.mailer.send_verification_code(email, code, int(self.verification_ttl.total_seconds() // 60))
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                current = await (await conn.execute(
                    "SELECT 1 FROM users WHERE id=? AND email=? AND email_verified=0 AND archived_at IS NULL",
                    (user_id, email),
                )).fetchone()
                if not current:
                    raise InvalidInput("Email уже подтверждён или аккаунт недоступен")
                await conn.execute(
                    "UPDATE verification_codes SET consumed_at = ? WHERE email = ? AND consumed_at IS NULL",
                    (iso(utc_now()), email),
                )
                await conn.execute(
                    "INSERT INTO verification_codes(user_id, email, code_hash, expires_at) VALUES (?, ?, ?, ?)",
                    (user_id, email, code_hash, iso(expires_at)),
                )
                await conn.commit()
                return {"email": email, "expires_at": iso(expires_at), **await self.verification_status(user_id)}
            except Exception:
                await conn.rollback()
                raise

    async def verify_email(
        self, email: str, code: str, user_agent: str | None = None, ip_address: str | None = None
    ) -> AuthenticatedSession:
        normalized = normalize_email(email)
        if not re.fullmatch(r"\d{6}", code):
            raise InvalidVerificationCode("Неверный код из письма")
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    """
                    SELECT vc.*, u.id AS account_id FROM verification_codes vc
                    JOIN users u ON u.id = vc.user_id
                    WHERE vc.email = ? AND vc.consumed_at IS NULL AND u.archived_at IS NULL
                    ORDER BY vc.id DESC LIMIT 1
                    """,
                    (normalized,),
                ) as cursor:
                    verification = await cursor.fetchone()
                if not verification:
                    raise InvalidVerificationCode("Неверный код из письма")
                if datetime.fromisoformat(verification["expires_at"]) <= utc_now():
                    await conn.execute(
                        "UPDATE verification_codes SET consumed_at = ? WHERE id = ?",
                        (iso(utc_now()), verification["id"]),
                    )
                    raise VerificationCodeExpired("Срок действия кода истёк. Отправьте новый код.")
                if int(verification["attempts"]) >= int(verification["max_attempts"]):
                    raise RateLimitExceeded("Слишком много попыток. Запросите новый код.")
                expected = self._hmac("email-code", f"{normalized}:{code}")
                if not hmac.compare_digest(expected, verification["code_hash"]):
                    await conn.execute(
                        "UPDATE verification_codes SET attempts = attempts + 1 WHERE id = ?",
                        (verification["id"],),
                    )
                    await conn.commit()
                    raise InvalidVerificationCode("Неверный код из письма")
                now = iso(utc_now())
                await conn.execute(
                    "UPDATE verification_codes SET consumed_at = ? WHERE id = ?",
                    (now, verification["id"]),
                )
                await conn.execute(
                    "UPDATE users SET email_verified = 1, updated_at = ? WHERE id = ?",
                    (now, verification["account_id"]),
                )
                await self._promote_primary_admin_locked(conn, int(verification["account_id"]))
                session = await self._create_session_locked(
                    conn, int(verification["account_id"]), user_agent, ip_address
                )
                await self._clear_rate_limit(conn, "register", normalized)
                await conn.commit()
                return session
            except (InvalidVerificationCode, VerificationCodeExpired, RateLimitExceeded):
                if conn.in_transaction:
                    await conn.commit()
                raise
            except Exception:
                await conn.rollback()
                raise

    async def login(
        self, email: str, password: str, user_agent: str | None = None, ip_address: str | None = None
    ) -> AuthenticatedSession:
        normalized = normalize_email(email)
        conn = await self._conn()
        if ip_address:
            await self.reserve_attempt("login-ip", ip_address, 30, timedelta(minutes=15))
        await self.reserve_attempt("login", normalized, 8, timedelta(minutes=15))
        async with conn.execute(
            "SELECT * FROM users WHERE email = ? AND archived_at IS NULL", (normalized,)
        ) as cursor:
            candidate = await cursor.fetchone()
        old_hash = candidate["password_hash"] if candidate else None
        valid = await self._verify_password(password, old_hash or passwords.DUMMY_HASH)
        if not valid or not old_hash:
            await self._record_login_failure(normalized)
            raise InvalidCredentials("Неверный email или пароль")
        # Password work must never hold SQLite's writer lock. Re-read the
        # credential inside the transaction to detect password resets/deletion
        # that happened while verification was in progress.
        upgraded_hash = None
        if passwords.needs_rehash(old_hash):
            upgraded_hash = await self._password_work(passwords.HASHER.hash, password)
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    "SELECT * FROM users WHERE email = ? AND archived_at IS NULL", (normalized,)
                ) as cursor:
                    user = await cursor.fetchone()
                if not user or user["password_hash"] != old_hash:
                    raise InvalidCredentials("Неверный email или пароль")
                if upgraded_hash:
                    await conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                                       (upgraded_hash, int(user["id"])))
                await self._clear_rate_limit(conn, "login", normalized)
                await self._promote_primary_admin_locked(conn, int(user["id"]))
                session = await self._create_session_locked(conn, int(user["id"]), user_agent, ip_address)
                await conn.commit()
                return session
            except (InvalidCredentials, EmailNotVerified, RateLimitExceeded):
                if conn.in_transaction:
                    await conn.commit()
                raise
            except Exception:
                await conn.rollback()
                raise

    async def request_password_reset(self, email: str, public_web_url: str, *, reserve_limit: bool = True) -> None:
        """Create and email a one-time reset link without revealing account existence."""
        normalized = normalize_email(email)
        base_url = public_web_url.strip().rstrip("/")
        if not url_origin(base_url) or urlsplit(base_url).query or urlsplit(base_url).fragment or (is_production() and not base_url.startswith("https://")):
            raise InvalidInput("Восстановление пароля временно недоступно. Попробуйте позже")

        if reserve_limit:
            await self.reserve_attempt("password-reset-request", normalized, 4, timedelta(hours=1))
        token: str | None = None
        token_hash: str | None = None
        expires_at = utc_now() + self.password_reset_ttl
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    """
                    SELECT id FROM users
                    WHERE email = ? AND email_verified = 1 AND password_hash IS NOT NULL
                      AND archived_at IS NULL
                    """,
                    (normalized,),
                ) as cursor:
                    user = await cursor.fetchone()
                if user:
                    token = secrets.token_urlsafe(48)
                    token_hash = self._token_hash(token)
                    now = iso(utc_now())
                    await conn.execute(
                        """
                        UPDATE password_reset_tokens SET consumed_at = ?
                        WHERE user_id = ? AND consumed_at IS NULL
                        """,
                        (now, int(user["id"])),
                    )
                    await conn.execute(
                        """
                        INSERT INTO password_reset_tokens(user_id, token_hash, expires_at)
                        VALUES (?, ?, ?)
                        """,
                        (int(user["id"]), token_hash, iso(expires_at)),
                    )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

        # The same successful HTTP response is returned for unknown addresses.
        if token is None or token_hash is None:
            return
        reset_url = f"{base_url}/reset-password?token={token}"
        try:
            await self.mailer.send_password_reset(
                normalized,
                reset_url,
                int(self.password_reset_ttl.total_seconds() // 60),
            )
        except Exception:
            async with self.database.writer() as conn:
                await conn.execute(
                    "DELETE FROM password_reset_tokens WHERE token_hash = ?", (token_hash,)
                )
                await conn.commit()
            raise

    async def reset_password(self, token: str, new_password: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{40,512}", token or ""):
            raise InvalidResetToken("Ссылка для восстановления недействительна")
        conn = await self._conn()
        token_hash = self._token_hash(token)
        # Reject random tokens before running the deliberately expensive bcrypt hash.
        async with conn.execute(
            """
            SELECT prt.expires_at, prt.consumed_at, u.archived_at
            FROM password_reset_tokens prt
            JOIN users u ON u.id = prt.user_id
            WHERE prt.token_hash = ?
            """,
            (token_hash,),
        ) as cursor:
            candidate = await cursor.fetchone()
        if not candidate or candidate["consumed_at"] or candidate["archived_at"]:
            raise InvalidResetToken("Ссылка для восстановления недействительна")
        if datetime.fromisoformat(candidate["expires_at"]) <= utc_now():
            raise PasswordResetExpired("Срок действия ссылки истёк")
        new_password_hash = await self._hash_password(new_password)
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    """
                    SELECT prt.*, u.archived_at FROM password_reset_tokens prt
                    JOIN users u ON u.id = prt.user_id
                    WHERE prt.token_hash = ?
                    """,
                    (token_hash,),
                ) as cursor:
                    reset = await cursor.fetchone()
                if not reset or reset["consumed_at"] or reset["archived_at"]:
                    raise InvalidResetToken("Ссылка для восстановления недействительна")
                now_dt = utc_now()
                now = iso(now_dt)
                if datetime.fromisoformat(reset["expires_at"]) <= now_dt:
                    await conn.execute(
                        "UPDATE password_reset_tokens SET consumed_at = ? WHERE id = ?",
                        (now, int(reset["id"])),
                    )
                    await conn.commit()
                    raise PasswordResetExpired("Срок действия ссылки истёк")
                await conn.execute(
                    "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                    (new_password_hash, now, int(reset["user_id"])),
                )
                await conn.execute(
                    "UPDATE password_reset_tokens SET consumed_at = ? WHERE user_id = ? AND consumed_at IS NULL",
                    (now, int(reset["user_id"])),
                )
                await conn.execute(
                    "UPDATE auth_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (now, int(reset["user_id"])),
                )
                await conn.commit()
            except PasswordResetExpired:
                raise
            except Exception:
                await conn.rollback()
                raise

    async def change_password(
        self,
        user_id: int,
        current_password: str,
        new_password: str,
        current_session_hash: str,
    ) -> None:
        validate_password(new_password)
        conn = await self._conn()
        await self.reserve_attempt("password-change", str(user_id), 8, timedelta(minutes=15))
        user = await (await conn.execute(
            "SELECT password_hash FROM users WHERE id = ? AND archived_at IS NULL", (user_id,)
        )).fetchone()
        old_hash = user["password_hash"] if user else None
        valid = await self._verify_password(current_password, old_hash or passwords.DUMMY_HASH)
        if not valid or not old_hash:
            raise InvalidCredentials("Текущий пароль указан неверно")
        if new_password == current_password:
            raise InvalidInput("Новый пароль должен отличаться от текущего")
        new_password_hash = await self._hash_password(new_password)
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    """SELECT u.password_hash FROM users u JOIN auth_sessions s ON s.user_id=u.id
                    WHERE u.id=? AND u.archived_at IS NULL AND s.token_hash=?
                      AND s.revoked_at IS NULL AND s.expires_at > ?""",
                    (user_id, current_session_hash, iso(utc_now())),
                ) as cursor:
                    user = await cursor.fetchone()
                if not user or user["password_hash"] != old_hash:
                    raise InvalidCredentials("Текущий пароль указан неверно")
                now = iso(utc_now())
                await conn.execute(
                    "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                    (new_password_hash, now, user_id),
                )
                await conn.execute(
                    """
                    UPDATE auth_sessions SET revoked_at = ?
                    WHERE user_id = ? AND token_hash <> ? AND revoked_at IS NULL
                    """,
                    (now, user_id, current_session_hash),
                )
                await conn.execute(
                    "UPDATE password_reset_tokens SET consumed_at = ? WHERE user_id = ? AND consumed_at IS NULL",
                    (now, user_id),
                )
                await self._clear_rate_limit(conn, "password-change", str(user_id))
                await conn.commit()
            except (InvalidCredentials, InvalidInput, RateLimitExceeded):
                if conn.in_transaction:
                    await conn.commit()
                raise
            except Exception:
                await conn.rollback()
                raise

    def oauth_state(self, provider: str, verifier: str, timestamp: int) -> str:
        return self._hmac("oauth-state", f"{provider}:{timestamp}:{verifier}")

    async def social_session(self, provider: str, subject: str, user_agent: str | None,
                             ip_address: str | None, *, track_login=False) -> AuthenticatedSession:
        # Only Telegram's signed profile ID is also an existing bot identity.
        telegram_id = int(subject) if provider == "telegram" else None
        key = None if telegram_id else provider + ":" + self._token_hash(subject)
        async with self.database.transaction() as conn:
            row = await (await conn.execute(
                """SELECT id, archived_at FROM users
                   WHERE oauth_key=? OR telegram_id=?
                      OR id=(SELECT user_id FROM oauth_identities WHERE oauth_key=?)""",
                (key, telegram_id, key)
            )).fetchone()
            if row:
                if row["archived_at"]:
                    raise InvalidCredentials()
                user_id = row["id"]
            else:
                cursor = await conn.execute(
                    """INSERT INTO users(oauth_key, telegram_id, reminder_sessions,
                       notification_topics, notification_channel) VALUES (?, ?, 0, 0, 'inbox')""",
                    (key, telegram_id),
                )
                user_id = cursor.lastrowid
                await oauth_stats.connected(conn, user_id, provider, "registration")
            if row and track_login:
                await oauth_stats.count(conn, provider, "returning")
            return await self._create_session_locked(conn, user_id, user_agent, ip_address)

    async def _create_session_locked(
        self, conn, user_id: int, user_agent: str | None, ip_address: str | None
    ) -> AuthenticatedSession:
        token = secrets.token_urlsafe(48)
        csrf_token = secrets.token_urlsafe(32)
        expires_at = utc_now() + self.session_ttl
        await conn.execute(
            """
            INSERT INTO auth_sessions(token_hash, csrf_hash, user_id, expires_at, user_agent, ip_hash, created_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self._token_hash(token), self._token_hash(csrf_token), user_id, iso(expires_at),
                (user_agent or "")[:300] or None,
                self._hmac("ip", ip_address) if ip_address else None,
                iso(utc_now()), iso(utc_now()),
            ),
        )
        await self._promote_primary_admin_locked(conn, user_id)
        async with conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)) as cursor:
            user = await cursor.fetchone()
        return AuthenticatedSession(token, csrf_token, iso(expires_at), self._public_user(user))

    async def authenticate_session(self, token: str) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{64}", token or ""):
            raise InvalidCredentials("Сессия недействительна. Войдите снова")
        await self._conn()
        # Session reads and refreshes cannot inherit a stale shared WAL snapshot.
        async with aiosqlite.connect(self.database.db_path, timeout=30) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT s.token_hash, s.csrf_hash, s.expires_at, s.last_seen_at, u.* FROM auth_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.revoked_at IS NULL AND u.archived_at IS NULL
                """,
                (self._token_hash(token),),
            ) as cursor:
                row = await cursor.fetchone()
            if not row or datetime.fromisoformat(row["expires_at"]) <= utc_now():
                raise InvalidCredentials("Сессия завершена. Войдите снова")
            last_seen = datetime.fromisoformat(row["last_seen_at"]).replace(tzinfo=timezone.utc)
            if utc_now() - last_seen >= self.session_idle_ttl:
                raise InvalidCredentials("Сессия завершена из-за отсутствия активности. Войдите снова")
            if utc_now() - last_seen >= timedelta(minutes=5):
                async with self.database.write_lock:
                    await conn.execute("UPDATE auth_sessions SET last_seen_at=? WHERE token_hash=? AND revoked_at IS NULL",
                                       (iso(utc_now()), self._token_hash(token)))
                    await conn.commit()
            if row["role"] != "superadmin" and is_primary_admin(
                row["email"] if row["email_verified"] else None, row["telegram_id"]
            ):
                async with self.database.write_lock:
                    await conn.execute(
                        "UPDATE users SET role = 'superadmin', updated_at = ? WHERE id = ?",
                        (iso(utc_now()), int(row["id"])),
                    )
                    await conn.commit()
                async with conn.execute(
                    """
                    SELECT s.token_hash, s.csrf_hash, s.expires_at, s.last_seen_at, u.* FROM auth_sessions s
                    JOIN users u ON u.id = s.user_id
                    WHERE s.token_hash = ? AND s.revoked_at IS NULL AND u.archived_at IS NULL
                    """,
                    (self._token_hash(token),),
                ) as cursor:
                    row = await cursor.fetchone()
                if not row:
                    raise InvalidCredentials("Сессия завершена. Войдите снова")
            result = self._public_user(row)
            result["csrf_hash"] = row["csrf_hash"]
            result["session_token_hash"] = row["token_hash"]
            return result

    def verify_csrf(self, csrf_token: str | None, expected_hash: str) -> bool:
        return bool(csrf_token) and hmac.compare_digest(self._token_hash(csrf_token or ""), expected_hash)

    async def logout(self, token: str) -> None:
        async with self.database.writer() as conn:
            await conn.execute(
                "UPDATE auth_sessions SET revoked_at = ? WHERE token_hash = ?",
                (iso(utc_now()), self._token_hash(token)),
            )
            await conn.commit()

    async def delete_account(self, user_id: int, current_password: str | None) -> None:
        """Permanently delete a user and records keyed outside users.id cascades."""
        conn = await self._conn()
        await self.reserve_attempt("account-delete", str(user_id), 8, timedelta(minutes=15))
        candidate = await (await conn.execute(
            "SELECT password_hash FROM users WHERE id=? AND archived_at IS NULL", (user_id,)
        )).fetchone()
        if not candidate:
            raise InvalidCredentials("Аккаунт не найден или уже удалён")
        old_hash = candidate["password_hash"]
        if old_hash and not await self._verify_password(current_password or "", old_hash):
            raise InvalidCredentials("Текущий пароль указан неверно")
        async with self.database.writer() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                async with conn.execute(
                    "SELECT * FROM users WHERE id = ? AND archived_at IS NULL",
                    (int(user_id),),
                ) as cursor:
                    user = await cursor.fetchone()
                if not user:
                    raise InvalidCredentials("Аккаунт не найден или уже удалён")
                if user["role"] != "user" or is_primary_admin(user["email"], user["telegram_id"]):
                    raise InvalidInput("Административный аккаунт нельзя удалить через пользовательский интерфейс")
                if user["password_hash"] != old_hash:
                    raise InvalidCredentials("Пароль изменён. Войдите снова")

                telegram_id = int(user["telegram_id"]) if user["telegram_id"] is not None else None
                # This legacy analytics table has no users foreign key.
                await conn.execute('DELETE FROM site_visits WHERE user_id=?', (int(user_id),))
                # Public contact forms can be linked only by the supplied contact.
                contacts = [str(value).strip().casefold() for value in
                            (user['email'], user['telegram_username']) if value]
                for contact in contacts:
                    await conn.execute('''DELETE FROM admin_feedback_messages
                        WHERE lower(trim(sender_contact)) IN (?,?)''', (contact, '@' + contact.lstrip('@')))
                if telegram_id is not None:
                    for table in (
                        "event_reminder_sent",
                        "reaction_leaderboard_scores",
                        "reaction_leaderboard_profiles",
                        "race_game_scores",
                        "reflex_grid_scores",
                        "telegram_login_codes",
                        "admin_feedback_messages",
                        "telegram_deliveries",
                    ):
                        await conn.execute(
                            f'DELETE FROM "{table}" WHERE telegram_id = ?',
                            (telegram_id,),
                        )
                    await conn.execute(
                        "DELETE FROM telegram_link_sessions WHERE telegram_id = ?",
                        (telegram_id,),
                    )
                    await conn.execute('DELETE FROM delivery_progress WHERE recipient=?', (telegram_id,))
                    await conn.execute('DELETE FROM bot_reply_buttons WHERE chat_id=?', (str(telegram_id),))
                    await conn.execute(
                        "DELETE FROM account_merge_log WHERE telegram_id = ?",
                        (telegram_id,),
                    )

                await conn.execute(
                    "DELETE FROM account_merge_log WHERE source_user_id = ? OR target_user_id = ?",
                    (int(user_id), int(user_id)),
                )
                await conn.execute(
                    "DELETE FROM admin_audit_log WHERE actor_user_id = ? OR target_user_id = ?",
                    (int(user_id), int(user_id)),
                )

                rate_limit_keys = {
                    self._hmac("rate-limit", str(user_id)),
                }
                if user["email"]:
                    rate_limit_keys.add(self._hmac("rate-limit", str(user["email"]).lower()))
                for key in rate_limit_keys:
                    await conn.execute(
                        "DELETE FROM auth_rate_limits WHERE identifier_hash = ?",
                        (key,),
                    )

                # All tables with a users.id foreign key are removed by ON DELETE CASCADE.
                await conn.execute("DELETE FROM users WHERE id = ?", (int(user_id),))
                await conn.commit()
            except (InvalidCredentials, InvalidInput):
                await conn.rollback()
                raise
            except Exception:
                await conn.rollback()
                raise

    async def cleanup_expired(self) -> None:
        now = iso(utc_now())
        async with self.database.writer() as conn:
            await conn.execute("DELETE FROM auth_sessions WHERE expires_at <= ? OR revoked_at IS NOT NULL", (now,))
            await conn.execute("DELETE FROM verification_codes WHERE expires_at <= ?", (now,))
            await conn.execute("DELETE FROM password_reset_tokens WHERE expires_at <= ? OR consumed_at IS NOT NULL", (now,))
            await conn.execute("DELETE FROM oauth_pairings WHERE expires <= unixepoch()")
            await conn.execute("DELETE FROM auth_rate_limits WHERE window_expires_at <= ?", (now,))
            await conn.commit()
