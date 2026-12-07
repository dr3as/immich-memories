"""Verify Immich account continuity before accessing private library data."""

import asyncio
from dataclasses import dataclass, field
from time import monotonic
from uuid import UUID
from weakref import WeakKeyDictionary

from sqlalchemy import select
from sqlalchemy.engine import Engine

from app.database.schema import instance
from app.services.immich import ImmichClient

_IDENTITY_TTL_SECONDS = 60


@dataclass
class _IdentityCache:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    engine: Engine | None = None
    expires_at: float = 0.0


# Entries belong to a client and disappear when that client is released.
_checks: WeakKeyDictionary[ImmichClient, _IdentityCache] = WeakKeyDictionary()


class ImmichIdentityError(RuntimeError):
    """Library access is blocked until Immich identity can be verified."""


def _saved_identity(engine: Engine) -> UUID | None:
    with engine.connect() as db:
        value: UUID | None = db.scalar(select(instance.c.immich_user_id).where(instance.c.id == 1))
        return value


async def require_immich_identity(client: ImmichClient, engine: Engine) -> None:
    cache = _checks.get(client)
    if cache is None:
        cache = _IdentityCache()
        _checks[client] = cache
    async with cache.lock:
        if cache.engine is engine and monotonic() < cache.expires_at:
            return
        cache.engine = None
        cache.expires_at = 0.0
        saved = await asyncio.to_thread(_saved_identity, engine)
        if saved is None:
            raise ImmichIdentityError("Run the Immich connection check first.")
        if (await client.current_user()).id != saved:
            raise ImmichIdentityError(
                "The connected Immich account changed. Library access is blocked."
            )
        cache.engine = engine
        cache.expires_at = monotonic() + _IDENTITY_TTL_SECONDS
