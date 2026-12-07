"""Verify Immich account continuity before accessing private library data."""

import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.engine import Engine

from app.database.schema import instance
from app.services.immich import ImmichClient


class ImmichIdentityError(RuntimeError):
    """Library access is blocked until Immich identity can be verified."""


def _saved_identity(engine: Engine) -> UUID | None:
    with engine.connect() as db:
        value: UUID | None = db.scalar(select(instance.c.immich_user_id).where(instance.c.id == 1))
        return value


async def require_immich_identity(client: ImmichClient, engine: Engine) -> None:
    saved = await asyncio.to_thread(_saved_identity, engine)
    if saved is None:
        raise ImmichIdentityError("Run the Immich connection check first.")
    if (await client.current_user()).id != saved:
        raise ImmichIdentityError(
            "The connected Immich account changed. Library access is blocked."
        )
