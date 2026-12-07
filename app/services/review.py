"""Store and navigate one bounded, expiring review run per application user."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import batched
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, select, union_all
from sqlalchemy.engine import Connection, Engine

from app.database.schema import exclusions, review_items, review_runs
from app.services.discovery import DiscoveryQuery, DiscoveryResult, DiscoveryStopReason

_RUN_LIFETIME = timedelta(hours=24)
PAGE_SIZE = 60
ReviewSort = Literal["newest", "oldest", "random"]
ReviewFilter = Literal["all", "selected", "deselected"]


@dataclass(frozen=True, slots=True)
class View:
    sort: ReviewSort = "newest"
    filter: ReviewFilter = "all"
    page: int = 1


@dataclass(frozen=True, slots=True)
class ReviewRun:
    id: UUID
    seed: UUID
    stop_reason: DiscoveryStopReason


@dataclass(frozen=True, slots=True)
class ReviewItem:
    id: UUID
    date: datetime
    year: int
    names: tuple[str, ...] = field(repr=False)
    width: int | None
    height: int | None
    selected: bool


@dataclass(frozen=True, slots=True)
class ReviewPage:
    run: ReviewRun
    items: tuple[ReviewItem, ...] = field(repr=False)
    total: int
    selected: int
    filtered: int
    pages: int


def _cutoff() -> datetime:
    return datetime.now(UTC) - _RUN_LIFETIME


def clean_expired_reviews(engine: Engine) -> None:
    with engine.begin() as db:
        db.execute(review_runs.delete().where(review_runs.c.created_at <= _cutoff()))


def store_run(engine: Engine, query: DiscoveryQuery, month: int, result: DiscoveryResult) -> None:
    run_id = uuid4()
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        db.execute(review_runs.delete().where(review_runs.c.user_id == query.user_id))
        db.execute(
            review_runs.insert().values(
                id=run_id,
                user_id=query.user_id,
                month=month,
                start_year=query.start_year,
                end_year=query.end_year,
                exclude_current_year=query.exclude_current_year,
                person_ids=[str(person_id) for person_id in query.person_ids],
                stop_reason=result.stop_reason,
                created_at=datetime.now(UTC),
                random_seed=uuid4(),
            )
        )
        blocked = {
            asset_id
            for batch in batched((item.id for item in result.items), 250, strict=False)
            for asset_id in db.scalars(
                select(exclusions.c.asset_id).where(
                    exclusions.c.user_id == query.user_id, exclusions.c.asset_id.in_(batch)
                )
            )
        }
        items = [item for item in result.items if item.id not in blocked]
        if items:
            db.execute(
                review_items.insert(),
                [
                    {
                        "run_id": run_id,
                        "asset_id": item.id,
                        "position": position,
                        "local_date_time": item.local_date_time.replace(tzinfo=None),
                        "year": item.year,
                        "width": item.width,
                        "height": item.height,
                        "people": [
                            {"id": str(person.id), "name": person.name}
                            for person in item.people
                            if not person.is_hidden
                        ],
                    }
                    for position, item in enumerate(items)
                ],
            )


def _active_run(db: Connection, user_id: int) -> ReviewRun | None:
    row = db.execute(
        select(review_runs.c.id, review_runs.c.random_seed, review_runs.c.stop_reason).where(
            review_runs.c.user_id == user_id, review_runs.c.created_at > _cutoff()
        )
    ).first()
    return ReviewRun(row.id, row.random_seed, row.stop_reason) if row else None


def _ordered(
    db: Connection, run: ReviewRun, view: View, *, anchor: UUID | None = None
) -> tuple[list[UUID], int, int]:
    latest = view.sort == "newest"
    date = review_items.c.local_date_time
    rows = list(
        db.execute(
            select(review_items.c.asset_id, review_items.c.selected)
            .where(review_items.c.run_id == run.id)
            .order_by(date.desc() if latest else date, review_items.c.position)
        ).mappings()
    )
    total = len(rows)
    selected = sum(row.selected for row in rows)
    if view.filter != "all":
        rows = [
            row
            for row in rows
            if row.asset_id == anchor or row.selected == (view.filter == "selected")
        ]
    if view.sort == "random":
        rows.sort(key=lambda row: sha256(run.seed.bytes + row.asset_id.bytes).digest())
    return [row.asset_id for row in rows], total, selected


def _item(row: RowMapping) -> ReviewItem:
    return ReviewItem(
        row.asset_id,
        row.local_date_time,
        row.year,
        tuple(person["name"] for person in row.people),
        row.width,
        row.height,
        row.selected,
    )


def _items(db: Connection, run_id: UUID, ids: list[UUID]) -> tuple[ReviewItem, ...]:
    if not ids:
        return ()
    rows = db.execute(
        select(review_items).where(
            review_items.c.run_id == run_id, review_items.c.asset_id.in_(ids)
        )
    ).mappings()
    by_id = {row.asset_id: _item(row) for row in rows}
    return tuple(by_id[asset_id] for asset_id in ids)


def review_page(engine: Engine, user_id: int, view: View) -> ReviewPage | None:
    with engine.connect() as db:
        # Keep run, counters and item data in the same SQLite read snapshot.
        db.exec_driver_sql("BEGIN")
        run = _active_run(db, user_id)
        if run is None:
            return None
        ids, total, selected = _ordered(db, run, view)
        start = (view.page - 1) * PAGE_SIZE
        items = _items(db, run.id, ids[start : start + PAGE_SIZE])
        return ReviewPage(
            run,
            items,
            total,
            selected,
            len(ids),
            max(1, (len(ids) + PAGE_SIZE - 1) // PAGE_SIZE),
        )


def review_preview(
    engine: Engine, user_id: int, asset_id: UUID, view: View
) -> tuple[ReviewRun, ReviewItem, UUID | None, UUID | None] | None:
    with engine.connect() as db:
        db.exec_driver_sql("BEGIN")
        run = _active_run(db, user_id)
        if run is None:
            return None
        ids, _, _ = _ordered(db, run, view, anchor=asset_id)
        if asset_id not in ids:
            return None
        index = ids.index(asset_id)
        previous = ids[index - 1] if index else None
        following = ids[index + 1] if index + 1 < len(ids) else None
        (item,) = _items(db, run.id, [asset_id])
        return run, item, previous, following


def allows_thumbnail(engine: Engine, user_id: int, asset_id: UUID) -> bool:
    with engine.connect() as db:
        in_run = (
            select(review_items.c.asset_id)
            .join(review_runs, review_items.c.run_id == review_runs.c.id)
            .where(
                review_runs.c.user_id == user_id,
                review_runs.c.created_at > _cutoff(),
                review_items.c.asset_id == asset_id,
            )
        )
        excluded = select(exclusions.c.asset_id).where(
            exclusions.c.user_id == user_id, exclusions.c.asset_id == asset_id
        )
        return db.scalar(union_all(in_run, excluded).limit(1)) is not None


SelectionAction = Literal["save", "select_all", "deselect_all", "shuffle"]
SelectionStatus = Literal["saved", "missing", "stale"]


def update_selection(
    engine: Engine,
    user_id: int,
    run_id: UUID,
    view: View,
    action: SelectionAction,
    visible: tuple[UUID, ...],
    checked: frozenset[UUID],
) -> SelectionStatus:
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        run = _active_run(db, user_id)
        if run is None or run.id != run_id:
            return "missing"
        items = review_items.update().where(review_items.c.run_id == run.id)
        if action == "shuffle":
            db.execute(
                review_runs.update().where(review_runs.c.id == run.id).values(random_seed=uuid4())
            )
        elif action in ("select_all", "deselect_all"):
            db.execute(items.values(selected=action == "select_all"))
        else:
            ids, _, _ = _ordered(db, run, view)
            start = (view.page - 1) * PAGE_SIZE
            expected = tuple(ids[start : start + PAGE_SIZE])
            if visible != expected or not checked.issubset(expected):
                return "stale"
            if visible:
                db.execute(items.where(review_items.c.asset_id.in_(visible)).values(selected=False))
            if checked:
                db.execute(items.where(review_items.c.asset_id.in_(checked)).values(selected=True))
        return "saved"


def update_preview_selection(
    engine: Engine, user_id: int, run_id: UUID, asset_id: UUID, selected: bool
) -> bool:
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        run = _active_run(db, user_id)
        if run is None or run.id != run_id:
            return False
        return (
            db.scalar(
                review_items.update()
                .where(review_items.c.run_id == run.id, review_items.c.asset_id == asset_id)
                .values(selected=selected)
                .returning(review_items.c.asset_id)
            )
            is not None
        )
