"""Verify Immich account continuity before accessing private library data."""

import asyncio
from dataclasses import dataclass
from time import monotonic
from uuid import UUID
from weakref import WeakKeyDictionary

from sqlalchemy import select
from sqlalchemy.engine import Engine

from app.database.schema import instance
from app.services.immich import ImmichClient, ImmichError

_IDENTITY_TTL_SECONDS = 60


class ImmichIdentityError(RuntimeError):
    """Library access is blocked until Immich identity can be verified."""


@dataclass(frozen=True, slots=True)
class _IdentityFailure:
    error_type: type[ImmichIdentityError] | type[ImmichError]
    message: str


@dataclass(slots=True)
class _IdentityCache:
    expires_at: float = 0.0
    in_flight: asyncio.Task[_IdentityFailure | None] | None = None


# Entries belong to a client and database and disappear when either is released.
_checks: WeakKeyDictionary[ImmichClient, WeakKeyDictionary[Engine, _IdentityCache]] = (
    WeakKeyDictionary()
)


def _saved_identity(engine: Engine) -> UUID | None:
    with engine.connect() as db:
        value: UUID | None = db.scalar(select(instance.c.immich_user_id).where(instance.c.id == 1))
        return value


async def _refresh(
    client: ImmichClient, engine: Engine, cache: _IdentityCache
) -> _IdentityFailure | None:
    try:
        saved = await asyncio.to_thread(_saved_identity, engine)
        if saved is None:
            return _IdentityFailure(ImmichIdentityError, "Run the Immich connection check first.")
        try:
            account = await client.current_user()
        except ImmichError as exc:
            return _IdentityFailure(type(exc), "Could not verify the Immich account.")
        if account.id != saved:
            return _IdentityFailure(
                ImmichIdentityError,
                "The connected Immich account changed. Library access is blocked.",
            )
        cache.expires_at = monotonic() + _IDENTITY_TTL_SECONDS
        return None
    finally:
        cache.in_flight = None


def _observe_task(task: asyncio.Task[_IdentityFailure | None]) -> None:
    # A refresh can outlive every caller. Retrieve unexpected task exceptions
    # even when the last waiter disconnected.
    if not task.cancelled():
        task.exception()


async def require_immich_identity(client: ImmichClient, engine: Engine) -> None:
    cache_by_engine = _checks.setdefault(client, WeakKeyDictionary())
    cache = cache_by_engine.setdefault(engine, _IdentityCache())
    if monotonic() < cache.expires_at:
        return

    # The client and its callers use one event loop. There is no suspension
    # between checking the slot and publishing the new task.
    task = cache.in_flight
    if task is None:
        cache.expires_at = 0.0
        task = asyncio.create_task(_refresh(client, engine, cache))
        cache.in_flight = task
        task.add_done_callback(_observe_task)

    failure = await asyncio.shield(task)
    if failure is not None:
        # Each request raises its own exception and traceback.
        raise failure.error_type(failure.message) from None


async def cancel_identity_checks(client: ImmichClient) -> None:
    """Stop orphaned refreshes before the application closes the shared client."""
    caches = _checks.pop(client, None)
    if caches is None:
        return
    tasks = [cache.in_flight for cache in caches.values() if cache.in_flight is not None]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
