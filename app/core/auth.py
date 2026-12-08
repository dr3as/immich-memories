"""Account credentials, session lifecycle and login throttling."""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from hashlib import sha256
from secrets import token_urlsafe
from time import monotonic

import sqlalchemy as sa
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.database.schema import normalize_username, sessions, settings, users

PASSWORD_MAX = 1024
_BOOTSTRAP_ACCOUNT = "admin"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)
_hasher = PasswordHasher()
_logger = logging.getLogger("uvicorn.error").getChild("authentication")


@cache
def _dummy_hash() -> str:
    # One fixed target per process, initialized before the server accepts requests.
    return _hasher.hash(token_urlsafe(32))


def username_key(username: str) -> str | None:
    if not 1 <= len(username) <= 128 or username != username.strip() or not username.isprintable():
        return None
    key = normalize_username(username)
    return key if key.strip() else None


_PASSWORD_IDENTITY_ERROR = (
    "The new password must differ from the default password and your username."  # noqa: S105 - validation message
)
PASSWORD_CONFIRM_ERROR = "The new passwords do not match."  # noqa: S105 - validation message


def password_error(
    password: str, username: str, current: str, *, previous_username: str | None = None
) -> str | None:
    normalized = normalize_username(password)
    if normalized in {_BOOTSTRAP_ACCOUNT, normalize_username(username)} or (
        previous_username is not None and normalized == normalize_username(previous_username)
    ):
        return _PASSWORD_IDENTITY_ERROR
    if not 12 <= len(password) <= PASSWORD_MAX:
        return "The new password must be 12 to 1024 characters."
    if hmac.compare_digest(password.encode(), current.encode()):
        return "The new password must differ from the current password."
    return None


def password_policy(password: str, username: str, current: str) -> bool:
    return password_error(password, username, current) is None


def valid_token(value: str | None) -> bool:
    return value is not None and _TOKEN.fullmatch(value) is not None


def _digest(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class Account:
    id: int
    username: str
    role: str
    password_hash: str = field(repr=False)
    must_change_password: bool


@dataclass(frozen=True, slots=True)
class Session:
    id: str = field(repr=False)
    account: Account
    restricted: bool
    csrf_token: str = field(repr=False)


class LoginThrottle:
    """Fixed windows bound memory and the number of verification attempts."""

    window_seconds = 60
    per_pair = 5
    global_limit = 60

    def __init__(self) -> None:
        self._expires = 0.0
        self._total = 0
        self._counts: dict[tuple[str, str], int] = {}

    def allow(self, client: str, key: str) -> float | None:
        now = monotonic()
        if now >= self._expires:
            self._expires = now + self.window_seconds
            self._total = 0
            self._counts.clear()
        pair = (client, key)
        count = self._counts.get(pair, 0)
        if self._total >= self.global_limit or count >= self.per_pair:
            return None
        self._total += 1
        self._counts[pair] = count + 1
        return self._expires

    def verified(self, client: str, key: str, window: float) -> None:
        # A slow verification must not clear a later window's attempts.
        if self._expires == window:
            self._counts.pop((client, key), None)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def _verify(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def _account(row: sa.RowMapping) -> Account:
    return Account(
        row["id"], row["username"], row["role"], row["password_hash"], row["must_change_password"]
    )


class Auth:
    def __init__(self, engine: Engine, config: Settings) -> None:
        self.engine = engine
        self._idle = timedelta(seconds=config.session_idle_seconds)
        self._absolute = timedelta(seconds=config.session_absolute_seconds)
        self._hash_slots = asyncio.Semaphore(2)
        self._hash_tasks: set[asyncio.Task[object]] = set()
        self.throttle = LoginThrottle()
        self._default_admins: dict[int, tuple[str, str]] = {}

    def bootstrap(self) -> None:
        _dummy_hash()
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if db.scalar(sa.select(users.c.id).limit(1)) is None:
                user_id = db.execute(
                    users.insert()
                    .values(
                        username=_BOOTSTRAP_ACCOUNT,
                        username_key=_BOOTSTRAP_ACCOUNT,
                        password_hash=_hasher.hash(_BOOTSTRAP_ACCOUNT),
                        role="admin",
                        must_change_password=True,
                    )
                    .returning(users.c.id)
                ).scalar_one()
                db.execute(settings.insert().values(user_id=user_id))
            admins = db.execute(
                sa.select(users.c.id, users.c.username, users.c.password_hash).where(
                    users.c.role == "admin"
                )
            ).all()
        self._default_admins = {
            row.id: (row.username, row.password_hash)
            for row in admins
            if _verify(row.password_hash, _BOOTSTRAP_ACCOUNT)
        }
        if self._default_admins:
            _logger.warning("Default administrator password must be changed using local access")

    async def default_admin_warning(self) -> bool:
        if not self._default_admins:
            return False
        return await asyncio.to_thread(self._has_default_admin)

    def _has_default_admin(self) -> bool:
        # Compare startup fingerprints so that database changes from another process
        # (including the recovery CLI) are visible without running Argon2 per request.
        with self.engine.connect() as db:
            rows = db.execute(
                sa.select(users.c.id, users.c.username, users.c.password_hash).where(
                    users.c.role == "admin", users.c.id.in_(self._default_admins)
                )
            )
            return any(
                self._default_admins[row.id] == (row.username, row.password_hash) for row in rows
            )

    def is_admin(self, db: Connection, session: Session) -> bool:
        return (
            db.scalar(
                sa.select(sessions.c.id)
                .select_from(sessions.join(users, sessions.c.user_id == users.c.id))
                .where(
                    sessions.c.id == session.id,
                    sessions.c.user_id == session.account.id,
                    ~self._expired(datetime.now(UTC)),
                    sessions.c.password_change_only.is_(False),
                    users.c.must_change_password.is_(False),
                    users.c.role == "admin",
                )
            )
            is not None
        )

    async def verify(self, password_hash: str, password: str) -> bool:
        return await self._hash_work(_verify, password_hash, password)

    async def hash(self, password: str) -> str:
        return await self._hash_work(_hasher.hash, password)

    async def _hash_work[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        async def run() -> T:
            async with self._hash_slots:
                return await asyncio.to_thread(function, *args, **kwargs)

        # Cancelling the request must not release a slot while its worker is active.
        task = asyncio.create_task(run())
        self._hash_tasks.add(task)
        task.add_done_callback(self._hash_tasks.discard)
        return await asyncio.shield(task)

    def account(self, key: str) -> Account | None:
        with self.engine.connect() as db:
            row = db.execute(sa.select(users).where(users.c.username_key == key)).mappings().first()
            return _account(row) if row is not None else None

    def _expired(self, now: datetime) -> sa.ColumnElement[bool]:
        return sa.or_(
            sessions.c.absolute_expires_at <= now, sessions.c.last_seen_at <= now - self._idle
        )

    def clean_expired(self) -> None:
        with self.engine.begin() as db:
            db.execute(sessions.delete().where(self._expired(datetime.now(UTC))))

    def session(self, token: str) -> Session | None:
        now = datetime.now(UTC)
        session_id = _digest(token)
        with self.engine.begin() as db:
            row = (
                db.execute(
                    sa.select(
                        users,
                        sessions.c.password_change_only,
                        sessions.c.csrf_token,
                        sessions.c.last_seen_at,
                        sessions.c.absolute_expires_at,
                    )
                    .select_from(sessions.join(users, sessions.c.user_id == users.c.id))
                    .where(sessions.c.id == session_id)
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            if row["absolute_expires_at"] <= now or row["last_seen_at"] <= now - self._idle:
                db.execute(sessions.delete().where(sessions.c.id == session_id, self._expired(now)))
                return None
            # Short idle windows need finer refreshes to remain usable.
            refresh_cutoff = now - min(timedelta(seconds=60), self._idle / 2)
            if row["last_seen_at"] <= refresh_cutoff:
                db.execute(
                    sessions.update()
                    .where(
                        sessions.c.id == session_id,
                        ~self._expired(now),
                        sessions.c.last_seen_at <= refresh_cutoff,
                    )
                    .values(last_seen_at=now)
                )
            account = _account(row)
        return Session(
            session_id,
            account,
            row["password_change_only"] or account.must_change_password,
            row["csrf_token"],
        )

    def _new_session(self, db: Connection, account: Account) -> str:
        token = token_urlsafe(32)
        now = datetime.now(UTC)
        db.execute(
            sessions.insert().values(
                id=_digest(token),
                user_id=account.id,
                created_at=now,
                last_seen_at=now,
                absolute_expires_at=now + self._absolute,
                password_change_only=account.must_change_password,
                csrf_token=token_urlsafe(32),
            )
        )
        return token

    async def login(
        self, key: str, password: str, old_token: str | None
    ) -> tuple[str, bool] | None:
        account = await asyncio.to_thread(self.account, key)
        candidate = account.password_hash if account else _dummy_hash()
        if not await self.verify(candidate, password) or account is None:
            return None
        rehash = await self.hash(password) if _hasher.check_needs_rehash(candidate) else None
        return await asyncio.to_thread(self._finish_login, account, key, old_token, rehash)

    def _finish_login(
        self, account: Account, key: str, old_token: str | None, rehash: str | None
    ) -> tuple[str, bool] | None:
        candidate = account.password_hash
        with self.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            row = (
                db.execute(
                    sa.select(users).where(
                        users.c.id == account.id,
                        users.c.password_hash == candidate,
                        users.c.username_key == key,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            account = _account(row)
            if rehash is not None:
                db.execute(
                    users.update().where(users.c.id == account.id).values(password_hash=rehash)
                )
            if old_token is not None and valid_token(old_token):
                db.execute(sessions.delete().where(sessions.c.id == _digest(old_token)))
            token = self._new_session(db, account)
            if rehash is not None and self._default_admins.get(account.id) == (
                account.username,
                candidate,
            ):
                self._default_admins[account.id] = (account.username, rehash)
        return token, account.must_change_password

    def logout(self, session: Session) -> None:
        with self.engine.begin() as db:
            db.execute(sessions.delete().where(sessions.c.id == session.id))

    def update_account(
        self, session: Session, username: str, key: str, password_hash: str | None
    ) -> str | None:
        account = session.account
        try:
            with self.engine.begin() as db:
                db.exec_driver_sql("BEGIN IMMEDIATE")
                now = datetime.now(UTC)
                if (
                    db.scalar(
                        sa.select(sessions.c.id).where(
                            sessions.c.id == session.id, ~self._expired(now)
                        )
                    )
                    is None
                ):
                    return None
                row = (
                    db.execute(
                        users.update()
                        .where(
                            users.c.id == account.id,
                            users.c.password_hash == account.password_hash,
                        )
                        .values(
                            username=username,
                            username_key=key,
                            password_hash=password_hash or account.password_hash,
                            must_change_password=account.must_change_password
                            and password_hash is None,
                            updated_at=now,
                        )
                        .returning(users)
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    return None
                db.execute(sessions.delete().where(sessions.c.user_id == account.id))
                return self._new_session(db, _account(row))
        except IntegrityError:
            return None
