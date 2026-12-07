"""List Immich people and manage an application's user-specific selection."""

import asyncio
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine

from app.database.schema import MAX_SELECTED_PEOPLE, selected_people
from app.services.identity import require_immich_identity
from app.services.immich import ImmichClient

_MAX_SCANNED = 2_000


class SelectionError(ValueError):
    """A selection cannot be saved."""


@dataclass(frozen=True, slots=True)
class PersonChoice:
    id: UUID
    name: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PeopleListing:
    choices: tuple[PersonChoice, ...] = field(repr=False)
    selected: frozenset[UUID] = field(repr=False)
    stale_count: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class _Directory:
    choices: tuple[PersonChoice, ...]
    unnamed: frozenset[UUID]
    hidden: frozenset[UUID]
    truncated: bool

    def preserve(self, saved: UUID, offered: frozenset[UUID]) -> bool:
        if saved in offered or saved in self.hidden:
            return False
        return saved in self.unnamed or self.truncated

    def stale(self, saved: UUID, offered: frozenset[UUID]) -> bool:
        return saved not in offered and not self.preserve(saved, offered)


async def _directory(client: ImmichClient, engine: Engine, *, include_unnamed: bool) -> _Directory:
    await require_immich_identity(client, engine)
    choices: dict[UUID, PersonChoice] = {}
    unnamed: set[UUID] = set()
    hidden: set[UUID] = set()
    truncated = False
    scanned = 0
    async for person in client.iter_people(size=100):
        if scanned == _MAX_SCANNED:
            truncated = True
            break
        scanned += 1
        if person.is_hidden:
            hidden.add(person.id)
        elif name := person.name.strip():
            choices[person.id] = PersonChoice(person.id, name)
        elif include_unnamed:
            choices[person.id] = PersonChoice(person.id, "")
        else:
            unnamed.add(person.id)

    for person_id in hidden:
        choices.pop(person_id, None)
    ordered = tuple(
        sorted(choices.values(), key=lambda person: (person.name.casefold(), person.id))
    )
    return _Directory(ordered, frozenset(unnamed), frozenset(hidden), truncated)


def _saved(db: Connection, user_id: int) -> tuple[UUID, ...]:
    return tuple(
        db.scalars(
            select(selected_people.c.person_id)
            .where(selected_people.c.user_id == user_id)
            .order_by(selected_people.c.position)
        )
    )


def saved_person_ids(engine: Engine, user_id: int) -> tuple[UUID, ...]:
    with engine.connect() as db:
        return _saved(db, user_id)


async def list_people(
    client: ImmichClient, engine: Engine, user_id: int, *, include_unnamed: bool = False
) -> PeopleListing:
    directory = await _directory(client, engine, include_unnamed=include_unnamed)
    saved = frozenset(await asyncio.to_thread(saved_person_ids, engine, user_id))
    offered = frozenset(person.id for person in directory.choices)
    stale = sum(directory.stale(person_id, offered) for person_id in saved)
    return PeopleListing(directory.choices, saved & offered, stale, directory.truncated)


def _replace(
    engine: Engine, user_id: int, selected: tuple[UUID, ...], directory: _Directory
) -> None:
    offered = frozenset(person.id for person in directory.choices)
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        preserved = tuple(
            person_id for person_id in _saved(db, user_id) if directory.preserve(person_id, offered)
        )
        # Keep unchecked-visibility selections separate from choices the user can change.
        ids = tuple(person_id for person_id in selected if person_id in offered) + preserved
        if len(ids) > MAX_SELECTED_PEOPLE:
            raise SelectionError(
                "Choose at most 25 people, including saved people outside this view."
            )
        db.execute(selected_people.delete().where(selected_people.c.user_id == user_id))
        if ids:
            db.execute(
                selected_people.insert(),
                [
                    {"user_id": user_id, "person_id": person_id, "position": position}
                    for position, person_id in enumerate(ids)
                ],
            )


async def save_people(
    client: ImmichClient,
    engine: Engine,
    user_id: int,
    person_ids: tuple[UUID, ...],
    *,
    include_unnamed: bool = False,
) -> None:
    if len(person_ids) > MAX_SELECTED_PEOPLE:
        raise SelectionError("Choose at most 25 people.")
    directory = await _directory(client, engine, include_unnamed=include_unnamed)
    await asyncio.to_thread(_replace, engine, user_id, tuple(dict.fromkeys(person_ids)), directory)
