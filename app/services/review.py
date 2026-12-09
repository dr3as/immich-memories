"""Store and navigate saved searches and review results for each user."""

from calendar import month_name
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from itertools import batched
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Integer, RowMapping, func, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.sql import Select

from app.database.schema import exclusions, review_items, review_runs
from app.services.discovery import (
    DiscoveryItem,
    DiscoveryQuery,
    DiscoveryResult,
    DiscoveryStopReason,
    moment_keepers,
)

MAX_SAVED_SEARCHES = 50
MAX_SEARCH_NAME = 100
PAGE_SIZES = (60, 120, 240)
PageSize = Literal[60, 120, 240]
DEFAULT_PAGE_SIZE: PageSize = 120
ReviewSort = Literal["newest", "oldest", "random"]
ReviewFilter = Literal["all", "selected", "deselected"]


@dataclass(frozen=True, slots=True)
class View:
    sort: ReviewSort = "newest"
    filter: ReviewFilter = "all"
    page: int = 1
    per_page: PageSize = DEFAULT_PAGE_SIZE
    year: int | None = None


@dataclass(frozen=True, slots=True)
class ReviewRun:
    id: UUID
    seed: UUID
    stop_reason: DiscoveryStopReason
    custom_name: str | None
    month: int
    start_year: int | None
    end_year: int | None
    exclude_current_year: bool
    moment_minutes: int | None
    people_count: int

    @property
    def month_label(self) -> str:
        return month_name[self.month]

    @property
    def name(self) -> str:
        people = "person" if self.people_count == 1 else "people"
        return self.custom_name or (
            f"{self.month_label}, {self.start_year or 'earliest'}\u2013"
            f"{self.end_year or 'latest'}, "
            f"{self.people_count} {people}"
        )


@dataclass(frozen=True, slots=True)
class ReviewItem:
    id: UUID
    date: datetime
    year: int
    names: tuple[str, ...] = field(repr=False)
    width: int | None
    height: int | None
    selected: bool


class ReviewYearError(ValueError):
    """The selected year is absent from the current user's review run."""


@dataclass(frozen=True, slots=True)
class ReviewYear:
    year: int
    selected: int
    total: int


@dataclass(frozen=True, slots=True)
class ReviewPage:
    run: ReviewRun
    items: tuple[ReviewItem, ...] = field(repr=False)
    total: int
    selected: int
    filtered: int
    pages: int
    years: tuple[ReviewYear, ...]


class SavedSearchLimitError(ValueError):
    """The owner has reached the limit and all existing searches are named."""


def store_run(engine: Engine, query: DiscoveryQuery, month: int, result: DiscoveryResult) -> UUID:
    run_id = uuid4()
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        owned = review_runs.c.user_id == query.user_id
        count = db.scalar(select(func.count()).select_from(review_runs).where(owned))
        if count == MAX_SAVED_SEARCHES:
            oldest = db.scalar(
                select(review_runs.c.id)
                .where(owned, review_runs.c.name.is_(None))
                .order_by(review_runs.c.created_at, review_runs.c.id)
                .limit(1)
            )
            if oldest is None:
                raise SavedSearchLimitError(
                    f"All {MAX_SAVED_SEARCHES} saved searches have names. "
                    "Delete one before searching again."
                )
            db.execute(review_runs.delete().where(owned, review_runs.c.id == oldest))
        db.execute(
            review_runs.insert().values(
                id=run_id,
                user_id=query.user_id,
                month=month,
                moment_minutes=query.moment_minutes,
                start_year=query.start_year,
                end_year=query.end_year,
                exclude_current_year=query.exclude_current_year,
                person_ids=[str(person_id) for person_id in query.person_ids],
                stop_reason=result.stop_reason,
                created_at=datetime.now(UTC),
                random_seed=uuid4(),
            )
        )
        items = _eligible_items(db, query.user_id, result)
        _write_items(db, run_id, items, moment_keepers(items, query.moment_minutes))

    return run_id


def _eligible_items(db: Connection, user_id: int, result: DiscoveryResult) -> list[DiscoveryItem]:
    blocked = {
        asset_id
        for batch in batched((item.id for item in result.items), 250, strict=False)
        for asset_id in db.scalars(
            select(exclusions.c.asset_id).where(
                exclusions.c.user_id == user_id, exclusions.c.asset_id.in_(batch)
            )
        )
    }
    return [item for item in result.items if item.id not in blocked]


def _write_items(
    db: Connection, run_id: UUID, items: list[DiscoveryItem], keepers: set[UUID]
) -> None:
    if items:
        db.execute(
            review_items.insert(),
            [
                {
                    "run_id": run_id,
                    "asset_id": item.id,
                    "position": position,
                    "selected": item.id in keepers,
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


def refresh_query(
    engine: Engine, user_id: int, run_id: UUID
) -> tuple[DiscoveryQuery, frozenset[UUID]] | None:
    with engine.connect() as db:
        db.exec_driver_sql("BEGIN")
        row = (
            db.execute(
                select(
                    review_runs.c.month,
                    review_runs.c.start_year,
                    review_runs.c.end_year,
                    review_runs.c.exclude_current_year,
                    review_runs.c.person_ids,
                    review_runs.c.moment_minutes,
                ).where(review_runs.c.id == run_id, review_runs.c.user_id == user_id)
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        assets = frozenset(
            db.scalars(select(review_items.c.asset_id).where(review_items.c.run_id == run_id))
        )
    fields = dict(row)
    if fields["moment_minutes"] is None:
        # The interval was not recorded before saved searches were introduced.
        del fields["moment_minutes"]
    return DiscoveryQuery.model_validate({"user_id": user_id, **fields}), assets


@dataclass(frozen=True, slots=True)
class RefreshCounts:
    added: int
    removed: int


def refresh_run(
    engine: Engine, query: DiscoveryQuery, run_id: UUID, result: DiscoveryResult
) -> RefreshCounts | None:
    if result.truncated:
        raise ValueError("An incomplete search cannot refresh a saved run.")
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        if owned_run(db, query.user_id, run_id) is None:
            return None
        in_run = review_items.c.run_id == run_id
        existing = {
            asset_id: selected
            for asset_id, selected in db.execute(
                select(review_items.c.asset_id, review_items.c.selected).where(in_run)
            )
        }
        items = _eligible_items(db, query.user_id, result)
        ids = {item.id for item in items}
        keepers = moment_keepers(items, query.moment_minutes, existing=existing)
        db.execute(review_items.delete().where(in_run))
        _write_items(db, run_id, items, keepers)
        db.execute(
            review_runs.update().where(review_runs.c.id == run_id).values(stop_reason="complete")
        )
        return RefreshCounts(len(ids - existing.keys()), len(existing.keys() - ids))


def _runs(
    user_id: int,
) -> Select[
    tuple[
        UUID,
        UUID,
        DiscoveryStopReason,
        str | None,
        int,
        int | None,
        int | None,
        bool,
        int | None,
        int,
    ]
]:
    return select(
        review_runs.c.id,
        review_runs.c.random_seed,
        review_runs.c.stop_reason,
        review_runs.c.name,
        review_runs.c.month,
        review_runs.c.start_year,
        review_runs.c.end_year,
        review_runs.c.exclude_current_year,
        review_runs.c.moment_minutes,
        func.json_array_length(review_runs.c.person_ids).label("people_count"),
    ).where(review_runs.c.user_id == user_id)


def _run(row: RowMapping) -> ReviewRun:
    return ReviewRun(
        row.id,
        row.random_seed,
        row.stop_reason,
        row.name,
        row.month,
        row.start_year,
        row.end_year,
        row.exclude_current_year,
        row.moment_minutes,
        row.people_count,
    )


def owned_run(db: Connection, user_id: int, run_id: UUID) -> ReviewRun | None:
    row = db.execute(_runs(user_id).where(review_runs.c.id == run_id)).mappings().first()
    return _run(row) if row else None


def get_run(engine: Engine, user_id: int, run_id: UUID) -> ReviewRun | None:
    with engine.connect() as db:
        return owned_run(db, user_id, run_id)


def list_runs(engine: Engine, user_id: int) -> tuple[ReviewRun, ...]:
    with engine.connect() as db:
        return tuple(
            _run(row)
            for row in db.execute(
                _runs(user_id).order_by(review_runs.c.created_at.desc(), review_runs.c.id.desc())
            ).mappings()
        )


def rename_run(engine: Engine, user_id: int, run_id: UUID, name: str | None) -> bool:
    with engine.begin() as db:
        return (
            db.scalar(
                review_runs.update()
                .where(review_runs.c.user_id == user_id, review_runs.c.id == run_id)
                .values(name=name)
                .returning(review_runs.c.id)
            )
            is not None
        )


def delete_run(engine: Engine, user_id: int, run_id: UUID) -> bool:
    with engine.begin() as db:
        return (
            db.scalar(
                review_runs.delete()
                .where(review_runs.c.user_id == user_id, review_runs.c.id == run_id)
                .returning(review_runs.c.id)
            )
            is not None
        )


def _year_counts(db: Connection, run: ReviewRun) -> tuple[ReviewYear, ...]:
    year = review_items.c.year
    rows = db.execute(
        select(year, func.sum(review_items.c.selected.cast(Integer)), func.count())
        .where(review_items.c.run_id == run.id)
        .group_by(year)
        .order_by(year)
    )
    return tuple(ReviewYear(value, selected, total) for value, selected, total in rows)


def _require_year(db: Connection, run: ReviewRun, year: int | None) -> None:
    if (
        year is not None
        and db.scalar(
            select(review_items.c.year)
            .where(review_items.c.run_id == run.id, review_items.c.year == year)
            .limit(1)
        )
        is None
    ):
        raise ReviewYearError


def _ordered(
    db: Connection, run: ReviewRun, view: View, *, anchor: UUID | None = None
) -> list[UUID]:
    date = review_items.c.local_date_time
    query = (
        select(review_items.c.asset_id)
        .where(review_items.c.run_id == run.id)
        .order_by(date.desc() if view.sort == "newest" else date, review_items.c.position)
    )
    if view.year is not None:
        query = query.where(review_items.c.year == view.year)
    if view.filter != "all":
        matches = review_items.c.selected == (view.filter == "selected")
        query = query.where(
            matches if anchor is None else matches | (review_items.c.asset_id == anchor)
        )
    ids = list(db.scalars(query))
    if view.sort == "random":
        ids.sort(key=lambda asset_id: sha256(run.seed.bytes + asset_id.bytes).digest())
    return ids


def _page_ids(ids: list[UUID], view: View) -> list[UUID]:
    start = (view.page - 1) * view.per_page
    return ids[start : start + view.per_page]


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


def review_page(engine: Engine, user_id: int, run_id: UUID, view: View) -> ReviewPage | None:
    with engine.connect() as db:
        # Keep run, counters and item data in the same SQLite read snapshot.
        db.exec_driver_sql("BEGIN")
        run = owned_run(db, user_id, run_id)
        if run is None:
            return None
        years = _year_counts(db, run)
        if view.year is not None and all(entry.year != view.year for entry in years):
            raise ReviewYearError
        ids = _ordered(db, run, view)
        return ReviewPage(
            run,
            _items(db, run.id, _page_ids(ids, view)),
            sum(entry.total for entry in years),
            sum(entry.selected for entry in years),
            len(ids),
            max(1, (len(ids) + view.per_page - 1) // view.per_page),
            years,
        )


def review_preview(
    engine: Engine, user_id: int, run_id: UUID, asset_id: UUID, view: View
) -> tuple[ReviewRun, ReviewItem, UUID | None, UUID | None] | None:
    with engine.connect() as db:
        db.exec_driver_sql("BEGIN")
        run = owned_run(db, user_id, run_id)
        if run is None:
            return None
        _require_year(db, run, view.year)
        ids = _ordered(db, run, view, anchor=asset_id)
        if asset_id not in ids:
            return None
        index = ids.index(asset_id)
        previous = ids[index - 1] if index else None
        following = ids[index + 1] if index + 1 < len(ids) else None
        (item,) = _items(db, run.id, [asset_id])
        return run, item, previous, following


def allows_thumbnail(engine: Engine, user_id: int, asset_id: UUID, run_id: UUID | None) -> bool:
    with engine.connect() as db:
        if run_id is None:
            return (
                db.scalar(
                    select(exclusions.c.asset_id).where(
                        exclusions.c.user_id == user_id, exclusions.c.asset_id == asset_id
                    )
                )
                is not None
            )
        return (
            db.scalar(
                select(review_items.c.asset_id)
                .join(review_runs, review_items.c.run_id == review_runs.c.id)
                .where(
                    review_runs.c.id == run_id,
                    review_runs.c.user_id == user_id,
                    review_items.c.asset_id == asset_id,
                )
            )
            is not None
        )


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
    target_year: int | None = None,
) -> SelectionStatus:
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        run = owned_run(db, user_id, run_id)
        if run is None:
            return "missing"
        _require_year(db, run, view.year)
        if target_year != view.year:
            _require_year(db, run, target_year)
        items = review_items.update().where(review_items.c.run_id == run.id)
        if action == "shuffle":
            db.execute(
                review_runs.update().where(review_runs.c.id == run.id).values(random_seed=uuid4())
            )
        elif action in ("select_all", "deselect_all"):
            if view.year is not None:
                items = items.where(review_items.c.year == view.year)
            db.execute(items.values(selected=action == "select_all"))
        else:
            expected = tuple(_page_ids(_ordered(db, run, view), view))
            if visible != expected or not checked.issubset(expected):
                return "stale"
            if visible:
                db.execute(items.where(review_items.c.asset_id.in_(visible)).values(selected=False))
            if checked:
                db.execute(items.where(review_items.c.asset_id.in_(checked)).values(selected=True))
        return "saved"


def update_preview_selection(
    engine: Engine,
    user_id: int,
    run_id: UUID,
    asset_id: UUID,
    selected: bool,
    year: int | None = None,
) -> bool:
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        run = owned_run(db, user_id, run_id)
        if run is None:
            return False
        _require_year(db, run, year)
        items = review_items.update().where(
            review_items.c.run_id == run.id, review_items.c.asset_id == asset_id
        )
        if year is not None:
            items = items.where(review_items.c.year == year)
        return (
            db.scalar(items.values(selected=selected).returning(review_items.c.asset_id))
            is not None
        )
