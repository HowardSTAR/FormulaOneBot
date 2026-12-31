"""PostgreSQL-backed Telegram linking and deterministic account consolidation."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

from app.db import Database
from app.security import auth_secret
from app.services.auth_service import iso, utc_now

MergeStrategy = Literal["keep_web", "keep_telegram"]


class LinkError(RuntimeError):
    code = "link_error"


class LinkNotFound(LinkError):
    code = "link_not_found"


class LinkExpired(LinkError):
    code = "link_expired"


class LinkConflict(LinkError):
    code = "merge_strategy_required"


class LinkAlreadyUsed(LinkError):
    code = "link_already_used"


class AccountLinkService:
    link_ttl = timedelta(minutes=5)

    def __init__(self, database: Database, pepper: str | None = None):
        self.database = database
        self._pepper = auth_secret(pepper)

    async def _conn(self):
        if not self.database.conn:
            await self.database.connect()
        return self.database.conn

    def _hash(self, namespace: str, value: str) -> str:
        return hmac.new(self._pepper, f"{namespace}:{value}".encode(), hashlib.sha256).hexdigest()

    async def _reserve_code_attempt(self, action: str, actor_id: int) -> None:
        """Six-digit link codes need limits in the bot as well as in HTTP."""
        key = self._hash("rate-limit", str(actor_id))
        now = utc_now()
        async with self.database.transaction() as conn:
            row = await (await conn.execute(
                "SELECT attempts,window_expires_at FROM auth_rate_limits WHERE action=? AND identifier_hash=?",
                (action, key),
            )).fetchone()
            active = row and datetime.fromisoformat(row["window_expires_at"]) > now
            if active and int(row["attempts"]) >= 8:
                raise LinkError("Слишком много попыток ввода кода. Повторите через 15 минут")
            await conn.execute(
                """INSERT INTO auth_rate_limits(action,identifier_hash,attempts,window_expires_at)
                VALUES (?,?,?,?) ON CONFLICT(action,identifier_hash) DO UPDATE SET
                attempts=excluded.attempts,window_expires_at=excluded.window_expires_at""",
                (action, key, int(row["attempts"])+1 if active else 1,
                 row["window_expires_at"] if active else iso(now+timedelta(minutes=15))),
            )

    @staticmethod
    def _new_code() -> str:
        return f"{secrets.randbelow(1_000_000):06d}"

    async def _available_code(self, conn, purpose):
        # The caller holds BEGIN IMMEDIATE through the subsequent insert.
        lookup = {
            "web-short-code": "SELECT 1 FROM telegram_link_sessions WHERE short_code_hash=?",
            "bot-code": "SELECT 1 FROM telegram_login_codes WHERE code_hash=?",
        }[purpose]
        for _ in range(8):
            code = self._new_code()
            async with conn.execute(lookup, (self._hash(purpose, code),)) as cursor:
                if not await cursor.fetchone():
                    return code
        raise LinkError("Не удалось создать код. Повторите попытку позже")

    @staticmethod
    def _user(row: Any) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "email": row["email"],
            "telegram_id": row["telegram_id"],
            "email_verified": bool(row["email_verified"]),
        }

    async def create_web_link_session(self, web_user_id: int) -> dict[str, Any]:
        # Telegram /start payload is limited to 64 characters, including "link_".
        raw_token = f"{uuid.uuid4().hex}{secrets.token_urlsafe(16)}"
        expires_at = utc_now() + self.link_ttl
        async with self.database.transaction() as conn:
            async with conn.execute(
                "SELECT * FROM users WHERE id = ? AND (email_verified = 1 OR oauth_key IS NOT NULL) AND archived_at IS NULL",
                (web_user_id,),
            ) as cursor:
                user = await cursor.fetchone()
            if not user:
                raise LinkError("Сначала подтвердите email в профиле")
            await conn.execute(
                """
                UPDATE telegram_link_sessions SET status = 'cancelled', updated_at = ?
                WHERE web_user_id = ? AND status = 'pending'
                """,
                (iso(utc_now()), web_user_id),
            )
            short_code = await self._available_code(conn, "web-short-code")
            await conn.execute(
                """
                INSERT INTO telegram_link_sessions(
                    token_hash, token_hint, short_code_hash, web_user_id, expires_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    self._hash("link-token", raw_token),
                    raw_token[-16:],
                    self._hash("web-short-code", short_code),
                    web_user_id,
                    iso(expires_at),
                ),
            )
        return {"token": raw_token, "short_code": short_code, "expires_at": iso(expires_at)}

    async def inspect_web_link(self, token: str, telegram_id: int) -> dict[str, Any]:
        async with self.database.transaction() as conn:
            session = await self._get_pending_link(conn, token)
            claimed_by = session["telegram_id"]
            if claimed_by is not None and int(claimed_by) != int(telegram_id):
                raise LinkAlreadyUsed("Ссылка уже открыта другим аккаунтом Telegram. Создайте новую")
            await conn.execute(
                "UPDATE telegram_link_sessions SET telegram_id = ?, updated_at = ? WHERE token_hash = ?",
                (int(telegram_id), iso(utc_now()), session["token_hash"]),
            )
            async with conn.execute(
                "SELECT * FROM users WHERE id = ?", (session["web_user_id"],)
            ) as cursor:
                web_user = await cursor.fetchone()
            async with conn.execute(
                "SELECT * FROM users WHERE telegram_id = ? AND archived_at IS NULL",
                (int(telegram_id),),
            ) as cursor:
                telegram_user = await cursor.fetchone()
        conflict = bool(telegram_user and int(telegram_user["id"]) != int(web_user["id"]))
        return {
            "status": session["status"],
            "expires_at": session["expires_at"],
            "conflict": conflict,
            "web_user": self._user(web_user),
            "telegram_user": self._user(telegram_user) if telegram_user else None,
        }

    async def approve_web_link(
        self, token: str, telegram_id: int, strategy: MergeStrategy | None = None
    ) -> dict[str, Any]:
        async with self.database.transaction() as conn:
            session = await self._get_pending_link(conn, token)
            if session["telegram_id"] is not None and int(session["telegram_id"]) != int(telegram_id):
                raise LinkAlreadyUsed("Эта ссылка предназначена для другого аккаунта Telegram")
            result = await self._merge_accounts_locked(
                conn, int(session["web_user_id"]), int(telegram_id), strategy
            )
            await conn.execute(
                """
                UPDATE telegram_link_sessions SET
                    telegram_id = ?, status = 'approved', merge_policy = ?,
                    approved_at = ?, updated_at = ?
                WHERE token_hash = ?
                """,
                (
                    int(telegram_id), result["strategy"], iso(utc_now()), iso(utc_now()),
                    self._hash("link-token", token),
                ),
            )
            return result

    async def approve_web_short_code(
        self, short_code: str, telegram_id: int, strategy: MergeStrategy | None = None
    ) -> dict[str, Any]:
        await self._reserve_code_attempt("telegram-link-code", telegram_id)
        if not re.fullmatch(r"\d{6}", short_code):
            raise LinkNotFound("Неверный код. Проверьте его и повторите ввод")
        conn = await self._conn()
        async with conn.execute(
            "SELECT * FROM telegram_link_sessions WHERE short_code_hash = ?",
            (self._hash("web-short-code", short_code),),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise LinkNotFound("Неверный код. Проверьте его и повторите ввод")
        return await self._approve_link_row(row, telegram_id, strategy)

    async def approve_by_hint(
        self, token_hint: str, telegram_id: int, strategy: MergeStrategy | None = None
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{16}", token_hint):
            raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")
        conn = await self._conn()
        async with conn.execute(
            "SELECT * FROM telegram_link_sessions WHERE token_hint = ?", (token_hint,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")
        return await self._approve_link_row(row, telegram_id, strategy)

    async def cancel_by_hint(self, token_hint: str, telegram_id: int) -> None:
        async with self.database.transaction() as conn:
            cursor = await conn.execute(
                """
                UPDATE telegram_link_sessions SET status = 'cancelled', telegram_id = ?, updated_at = ?
                WHERE token_hint = ? AND status = 'pending' AND telegram_id = ?
                """,
                (int(telegram_id), iso(utc_now()), token_hint, int(telegram_id)),
            )
        if cursor.rowcount != 1:
            raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")

    async def _approve_link_row(
        self, row: Any, telegram_id: int, strategy: MergeStrategy | None
    ) -> dict[str, Any]:
        async with self.database.transaction() as conn:
            async with conn.execute(
                "SELECT * FROM telegram_link_sessions WHERE token_hash = ?", (row["token_hash"],)
            ) as cursor:
                current_row = await cursor.fetchone()
            if not current_row:
                raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")
            self._validate_pending_row(current_row)
            if current_row["telegram_id"] is not None and int(current_row["telegram_id"]) != int(telegram_id):
                raise LinkAlreadyUsed("Эта ссылка предназначена для другого аккаунта Telegram")
            result = await self._merge_accounts_locked(
                conn, int(current_row["web_user_id"]), int(telegram_id), strategy
            )
            await conn.execute(
                """
                UPDATE telegram_link_sessions SET telegram_id = ?, status = 'approved',
                    merge_policy = ?, approved_at = ?, updated_at = ?
                WHERE token_hash = ?
                """,
                (
                    int(telegram_id), result["strategy"], iso(utc_now()), iso(utc_now()),
                    current_row["token_hash"],
                ),
            )
            return result

    async def create_bot_code(self, telegram_id: int) -> dict[str, Any]:
        expires_at = utc_now() + self.link_ttl
        async with self.database.transaction() as conn:
            await conn.execute("INSERT OR IGNORE INTO users(telegram_id,reminder_sessions,notification_topics,notification_channel) VALUES (?,0,0,'inbox')", (int(telegram_id),))
            await conn.execute(
                "UPDATE telegram_login_codes SET status = 'cancelled' WHERE telegram_id = ? AND status = 'pending'",
                (int(telegram_id),),
            )
            code = await self._available_code(conn, "bot-code")
            await conn.execute(
                "INSERT INTO telegram_login_codes(code_hash, telegram_id, expires_at) VALUES (?, ?, ?)",
                (self._hash("bot-code", code), int(telegram_id), iso(expires_at)),
            )
        return {"code": code, "expires_at": iso(expires_at)}

    async def link_with_bot_code(
        self, web_user_id: int, code: str, strategy: MergeStrategy | None = None
    ) -> dict[str, Any]:
        await self._reserve_code_attempt("web-link-code", web_user_id)
        if not re.fullmatch(r"\d{6}", code):
            raise LinkNotFound("Неверный код. Проверьте его и повторите ввод")
        async with self.database.transaction() as conn:
            async with conn.execute(
                "SELECT * FROM telegram_login_codes WHERE code_hash = ?",
                (self._hash("bot-code", code),),
            ) as cursor:
                row = await cursor.fetchone()
            if not row:
                raise LinkNotFound("Неверный код. Проверьте его и повторите ввод")
            self._validate_pending_row(row)
            result = await self._merge_accounts_locked(
                conn, int(web_user_id), int(row["telegram_id"]), strategy
            )
            await conn.execute(
                "UPDATE telegram_login_codes SET status = 'approved', consumed_at = ? WHERE code_hash = ?",
                (iso(utc_now()), row["code_hash"]),
            )
            return result

    async def get_link_status(self, token: str, web_user_id: int) -> dict[str, Any]:
        conn = await self._conn()
        async with conn.execute(
            "SELECT status, telegram_id, expires_at, approved_at FROM telegram_link_sessions "
            "WHERE token_hash = ? AND web_user_id = ?",
            (self._hash("link-token", token), int(web_user_id)),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")
        status = row["status"]
        if status == "pending" and self._is_expired(row["expires_at"]):
            status = "expired"
        return {
            "status": status,
            "telegram_id": row["telegram_id"],
            "expires_at": row["expires_at"],
            "approved_at": row["approved_at"],
        }

    async def validate_public_token(self, token: str) -> None:
        conn = await self._conn()
        async with conn.execute(
            "SELECT status, expires_at FROM telegram_link_sessions WHERE token_hash = ?",
            (self._hash("link-token", token),),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")
        self._validate_pending_row(row)

    async def merge_accounts(
        self, web_user_id: int, telegram_id: int, strategy: MergeStrategy | None = None
    ) -> dict[str, Any]:
        async with self.database.transaction() as conn:
            result = await self._merge_accounts_locked(conn, web_user_id, telegram_id, strategy)
            return result

    async def _merge_accounts_locked(
        self, conn, web_user_id: int, telegram_id: int, strategy: MergeStrategy | None
    ) -> dict[str, Any]:
        async with conn.execute(
            "SELECT * FROM users WHERE id = ? AND archived_at IS NULL", (int(web_user_id),)
        ) as cursor:
            web_user = await cursor.fetchone()
        if not web_user or not (web_user["oauth_key"] or (web_user["email"] and web_user["email_verified"])):
            raise LinkError("Сначала подтвердите email в профиле")
        if web_user["telegram_id"] is not None:
            if int(web_user["telegram_id"]) != int(telegram_id):
                raise LinkConflict("Аккаунт сайта уже привязан к другому аккаунту Telegram")
            return {"user": self._user(web_user), "strategy": strategy or "keep_web", "merged": False}

        async with conn.execute(
            "SELECT * FROM users WHERE telegram_id = ? AND archived_at IS NULL", (int(telegram_id),)
        ) as cursor:
            telegram_user = await cursor.fetchone()
        from app.services.activity_service import is_primary_admin
        if (web_user["role"] != "user" or is_primary_admin(web_user["email"], telegram_id)
                or (telegram_user and telegram_user["role"] != "user")):
            raise LinkConflict("Привязка административных аккаунтов через этот интерфейс запрещена")
        if telegram_user and (telegram_user["email"] or telegram_user["password_hash"] or telegram_user["oauth_key"]):
            raise LinkConflict("Этот Telegram уже связан с другим аккаунтом сайта")
        if telegram_user and await (await conn.execute(
            "SELECT 1 FROM oauth_identities WHERE user_id=?", (telegram_user["id"],)
        )).fetchone():
            raise LinkConflict("Этот Telegram уже связан с другим способом входа")
        if not telegram_user:
            await conn.execute(
                "UPDATE users SET telegram_id = ?, updated_at = ? WHERE id = ?",
                (int(telegram_id), iso(utc_now()), int(web_user_id)),
            )
            async with conn.execute("SELECT * FROM users WHERE id = ?", (int(web_user_id),)) as cursor:
                result_user = await cursor.fetchone()
            return {"user": self._user(result_user), "strategy": "keep_web", "merged": False}

        if int(telegram_user["id"]) == int(web_user_id):
            return {"user": self._user(web_user), "strategy": strategy or "keep_web", "merged": False}
        if strategy not in ("keep_web", "keep_telegram"):
            raise LinkConflict("В обоих аккаунтах есть данные. Выберите, данные какого аккаунта сохранить")

        target_id = int(web_user_id if strategy == "keep_web" else telegram_user["id"])
        source_id = int(telegram_user["id"] if strategy == "keep_web" else web_user_id)
        await self._transfer_related_data(conn, source_id, target_id)
        await conn.execute(
            "UPDATE user_activity_events SET user_id = ? WHERE user_id = ?",
            (target_id, source_id),
        )

        await conn.execute("DELETE FROM oauth_pairings WHERE user_id IN (?,?)", (source_id, target_id))
        await conn.execute(
            "UPDATE oauth_connections SET user_id=? WHERE user_id=? AND source!='registration'",
            (target_id, source_id),
        )
        if strategy == "keep_telegram":
            await conn.execute("UPDATE oauth_identities SET user_id=? WHERE user_id=?", (target_id, source_id))
            await conn.execute("UPDATE auth_sessions SET user_id = ? WHERE user_id = ?", (target_id, source_id))
            await conn.execute("UPDATE verification_codes SET user_id = ? WHERE user_id = ?", (target_id, source_id))
            await conn.execute(
                "UPDATE telegram_link_sessions SET web_user_id = ? WHERE web_user_id = ?",
                (target_id, source_id),
            )

        await conn.execute(
            "UPDATE users SET language = COALESCE(language, (SELECT language FROM users WHERE id = ?)) WHERE id = ?",
            (source_id, target_id),
        )
        await conn.execute("DELETE FROM users WHERE id = ?", (source_id,))
        if strategy == "keep_web":
            await conn.execute(
                "UPDATE users SET telegram_id = ?, updated_at = ? WHERE id = ?",
                (int(telegram_id), iso(utc_now()), target_id),
            )
        else:
            await conn.execute(
                """
                UPDATE users SET email = ?, password_hash = ?, email_verified = ?, oauth_key = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    web_user["email"], web_user["password_hash"], web_user["email_verified"], web_user["oauth_key"],
                    iso(utc_now()), target_id,
                ),
            )
        await conn.execute(
            """
            INSERT INTO account_merge_log(source_user_id, target_user_id, telegram_id, strategy)
            VALUES (?, ?, ?, ?)
            """,
            (source_id, target_id, int(telegram_id), strategy),
        )
        async with conn.execute("SELECT * FROM users WHERE id = ?", (target_id,)) as cursor:
            result_user = await cursor.fetchone()
        return {"user": self._user(result_user), "strategy": strategy, "merged": True}

    @staticmethod
    async def _transfer_related_data(conn, source_id: int, target_id: int) -> None:
        from app.services.hub import one
        # The immutable journal refers to a wallet, not to the login method.
        source_wallet=await one(conn,'SELECT id FROM tt_wallet WHERE owner=?',(source_id,))
        if source_wallet:
            if await one(conn,'SELECT id FROM tt_wallet WHERE owner=?',(target_id,)):
                raise LinkConflict('У обоих аккаунтов есть операции TT Coins. Для объединения обратитесь в поддержку.')
            await conn.execute('UPDATE tt_wallet SET owner=? WHERE owner=?',(target_id,source_id))
            await conn.execute('UPDATE tt_inventory SET user_id=? WHERE user_id=?',(target_id,source_id))
        await conn.execute('UPDATE tickets SET owner=? WHERE owner=?',(target_id,source_id))
        await conn.execute('UPDATE ticket_queue SET recipient=? WHERE recipient=? AND NOT EXISTS (SELECT 1 FROM ticket_queue q WHERE q.recipient=? AND q.post=ticket_queue.post)',(target_id,source_id,target_id))
        # Do not let a merge silently substitute a different forecast for a paid pick.
        if await one(conn, """SELECT 1 FROM tt_bets b JOIN race_predictions r USING(season,round)
                  WHERE b.status='pending' AND
                  ((b.user_id=? AND r.user_id=?) OR
                   (b.market='contest' AND b.choice=? AND r.user_id=?) OR
                   (b.market='contest' AND b.choice=? AND b.user_id=?)) LIMIT 1""",
                     (source_id, target_id, str(source_id), target_id, str(target_id), source_id)):
            raise LinkConflict('У аккаунтов есть пересекающиеся прогнозы с активными ставками. Дождитесь расчёта этапа.')
        await conn.execute("UPDATE tt_bets SET user_id=? WHERE user_id=?", (target_id, source_id))
        await conn.execute("UPDATE tt_bets SET choice=? WHERE market='contest' AND choice=?",
                           (str(target_id), str(source_id)))
        await conn.execute("""UPDATE prediction_drafts d SET user_id=?,version=version+1
                     WHERE d.user_id=? AND NOT EXISTS (
                     SELECT 1 FROM prediction_drafts t WHERE t.user_id=? AND (t.season,t.round)=(d.season,d.round))""",
                     (target_id, source_id, target_id))
        await conn.execute("DELETE FROM prediction_drafts WHERE user_id=?", (source_id,))
        for table in ('tt_awards','tt_submissions'):
            await conn.execute(f'UPDATE {table} SET user_id=? WHERE user_id=? AND NOT EXISTS (SELECT 1 FROM {table} t WHERE t.user_id=? AND t.season={table}.season AND t.round={table}.round)',(target_id,source_id,target_id))
        await conn.execute('UPDATE fan_preferences SET user_id=? WHERE user_id=? AND NOT EXISTS (SELECT 1 FROM fan_preferences WHERE user_id=?)',(target_id,source_id,target_id))
        await conn.execute("INSERT OR IGNORE INTO fan_preferences(user_id,guide_status) VALUES(?,'existing')",(target_id,))
        await conn.execute("UPDATE fan_preferences SET guide_status='existing' WHERE user_id=? AND guide_status IS NULL",(target_id,))
        from app.services.trophies import transfer as transfer_trophies
        await transfer_trophies(conn, source_id, target_id)
        await conn.execute('''INSERT OR IGNORE INTO user_profile_guides(user_id,seen_at,status)
            SELECT ?,seen_at,status FROM user_profile_guides WHERE user_id=?''', (target_id,source_id))
        await conn.execute('DELETE FROM user_profile_guides WHERE user_id=?', (source_id,))
        await conn.execute('INSERT OR IGNORE INTO user_profile_avatars(user_id,helmet,suit,background) SELECT ?,helmet,suit,background FROM user_profile_avatars WHERE user_id=?', (target_id, source_id))
        await conn.execute('DELETE FROM user_profile_avatars WHERE user_id=?', (source_id,))
        await conn.execute('INSERT OR IGNORE INTO user_profile_styles(user_id,frame,color,background) SELECT ?,frame,color,background FROM user_profile_styles WHERE user_id=?', (target_id, source_id))
        await conn.execute('DELETE FROM user_profile_styles WHERE user_id=?', (source_id,))
        # Shared cards and first-touch attribution survive account linking too.
        await conn.execute('UPDATE engagement_shares SET owner_id=? WHERE owner_id=?', (target_id, source_id))
        await conn.execute('UPDATE engagement_referrals SET referrer_id=? WHERE referrer_id=?', (target_id, source_id))
        await conn.execute('INSERT OR IGNORE INTO engagement_referrals(user_id,referrer_id,token,created,activated,activity,season,round,returned) SELECT ?,referrer_id,token,created,activated,activity,season,round,returned FROM engagement_referrals WHERE user_id=?', (target_id, source_id))
        await conn.execute('DELETE FROM engagement_referrals WHERE user_id=? OR user_id=referrer_id', (source_id,))
        # Preserve private league ownership/membership when Telegram and web
        # identities merge, before ON DELETE CASCADE removes the source user.
        await conn.execute(
            "UPDATE prediction_leagues SET owner_id = ? WHERE owner_id = ?",
            (target_id, source_id),
        )
        await conn.execute(
            "INSERT OR IGNORE INTO prediction_league_members(league_id, user_id) "
            "SELECT league_id, ? FROM prediction_league_members WHERE user_id = ?",
            (target_id, source_id),
        )
        await conn.execute("DELETE FROM prediction_league_members WHERE user_id = ?", (source_id,))
        await conn.execute(
            "INSERT OR IGNORE INTO favorite_drivers(user_id, driver_code) "
            "SELECT ?, driver_code FROM favorite_drivers WHERE user_id = ?",
            (target_id, source_id),
        )
        await conn.execute(
            "INSERT OR IGNORE INTO favorite_teams(user_id, constructor_name) "
            "SELECT ?, constructor_name FROM favorite_teams WHERE user_id = ?",
            (target_id, source_id),
        )
        await conn.execute(
            "INSERT OR IGNORE INTO home_favorites(user_id, drivers, teams) "
            "SELECT ?, drivers, teams FROM home_favorites WHERE user_id = ?",
            (target_id, source_id),
        )
        await conn.execute(
            "INSERT OR IGNORE INTO race_votes(user_id, season, round, rating, created_at) "
            "SELECT ?, season, round, rating, created_at FROM race_votes WHERE user_id = ?",
            (target_id, source_id),
        )
        await conn.execute(
            "INSERT OR IGNORE INTO driver_votes(user_id, season, round, driver_code, created_at) "
            "SELECT ?, season, round, driver_code, created_at FROM driver_votes WHERE user_id = ?",
            (target_id, source_id),
        )
        await conn.execute(
            """
            INSERT OR IGNORE INTO prediction_profiles(
                user_id, display_name, created_at, updated_at
            )
            SELECT ?, display_name, created_at, updated_at
            FROM prediction_profiles WHERE user_id = ?
            """,
            (target_id, source_id),
        )
        await conn.execute(
            "DELETE FROM prediction_profiles WHERE user_id = ?",
            (source_id,),
        )
        # Keep the target account's prediction when both accounts submitted
        # the same round; otherwise move the source account's history.
        await conn.execute(
            """UPDATE race_predictions SET user_id = ? WHERE user_id = ?
            AND NOT EXISTS (SELECT 1 FROM race_predictions r WHERE r.user_id=?
                AND r.season=race_predictions.season AND r.round=race_predictions.round)""",
            (target_id, source_id, target_id),
        )
        await conn.execute(
            "DELETE FROM race_predictions WHERE user_id = ?",
            (source_id,),
        )

    async def _get_pending_link(self, conn, token: str):
        if not token or len(token) > 256:
            raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")
        async with conn.execute(
            "SELECT * FROM telegram_link_sessions WHERE token_hash = ?",
            (self._hash("link-token", token),),
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise LinkNotFound("Ссылка для привязки не найдена. Создайте новую")
        self._validate_pending_row(row)
        return row

    def _validate_pending_row(self, row: Any) -> None:
        if row["status"] != "pending":
            raise LinkAlreadyUsed("Эта ссылка уже использована или отменена. Создайте новую")
        if self._is_expired(row["expires_at"]):
            raise LinkExpired("Срок действия ссылки для привязки истёк. Создайте новую")

    @staticmethod
    def _is_expired(expires_at: str) -> bool:
        from datetime import datetime
        return datetime.fromisoformat(expires_at) <= utc_now()

    async def cleanup_expired(self) -> None:
        now = iso(utc_now())
        async with self.database.transaction() as conn:
            await conn.execute(
                "UPDATE telegram_link_sessions SET status = 'expired', updated_at = ? "
                "WHERE status = 'pending' AND expires_at <= ?",
                (now, now),
            )
            await conn.execute(
                "UPDATE telegram_login_codes SET status = 'expired' "
                "WHERE status = 'pending' AND expires_at <= ?",
                (now,),
            )
            # Keep recent status responses available for clients still polling.
            cutoff = iso(utc_now() - timedelta(days=1))
            await conn.execute("DELETE FROM telegram_login_codes WHERE expires_at < ?", (cutoff,))
            await conn.execute("DELETE FROM telegram_link_sessions WHERE expires_at < ?", (cutoff,))
