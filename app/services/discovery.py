"""Search one historical calendar month across years for an authenticated user."""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Annotated, Literal
from uuid import UUID

from pydantic import UUID4, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.engine import Engine

from app.config import Settings
from app.database.schema import MAX_SELECTED_PEOPLE, exclusions
from app.services.identity import ImmichIdentityError, require_immich_identity
from app.services.immich import (
    Asset,
    ImmichClient,
    PersonIds,
    SearchFilter,
    SearchFilterBranch,
    TakenAt,
)

_MIN_YEAR = 1900
_MAX_YEARS = 200
_MIN_SCAN_BUDGET = 25_000
_PAGE_SIZE = 250
_WINDOW = timedelta(hours=14)


DiscoveryIdentityError = ImmichIdentityError


class DiscoveryRangeError(ValueError):
    """The requested years are invalid for the configured current year."""


Year = Annotated[int, Field(ge=_MIN_YEAR, le=9999)]
Month = Annotated[int, Field(ge=1, le=12)]
MomentMinutes = Literal[0, 1, 5, 15]
MOMENT_CHOICES = ("0", "1", "5", "15")


class DiscoveryQuery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    user_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    person_ids: Annotated[tuple[UUID4, ...], Field(min_length=1, max_length=MAX_SELECTED_PEOPLE)]
    month: Month | None = None
    start_year: Year | None = None
    end_year: Year | None = None
    exclude_current_year: bool = True
    moment_minutes: MomentMinutes = 5


@dataclass(frozen=True, slots=True)
class DiscoveredPerson:
    id: UUID
    name: str = field(repr=False)
    is_hidden: bool


@dataclass(frozen=True, slots=True, repr=False)
class DiscoveryItem:
    id: UUID
    owner_id: UUID
    local_date_time: datetime
    year: int
    people: tuple[DiscoveredPerson, ...]
    checksum: str
    duplicate_id: UUID | None
    is_edited: bool
    width: int | None
    height: int | None
    thumbhash: str | None
    is_favorite: bool = False


DiscoveryStopReason = Literal["complete", "result_cap", "scan_cap", "page_cap"]


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    items: tuple[DiscoveryItem, ...] = field(default=(), repr=False)
    duplicates: int = 0
    unexpected: int = 0
    unusable_capture_date: int = 0
    outside_month: int = 0
    excluded: int = 0
    stop_reason: DiscoveryStopReason = "complete"

    @property
    def truncated(self) -> bool:
        return self.stop_reason != "complete"


def discovery_limit_message(result: DiscoveryResult) -> str | None:
    """Explain an incomplete result without needing any UI state."""
    return discovery_stop_message(result.stop_reason, len(result.items))


def discovery_stop_message(reason: DiscoveryStopReason, count: int) -> str | None:
    if reason == "complete":
        return None
    hint = "Narrow the year range or people to see more matches."
    if reason == "result_cap":
        noun = "photo" if count == 1 else "photos"
        return f"Showing the newest {count:,} matching {noun}. {hint}"
    limit = "asset scan" if reason == "scan_cap" else "page"
    return f"Search reached the {limit} limit. {hint}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _years(query: DiscoveryQuery, current: int) -> range:
    start = query.start_year or _MIN_YEAR
    end = query.end_year or current
    if start > end or end > current:
        raise DiscoveryRangeError(
            "Choose an ordered year range ending no later than the current year."
        )
    if query.exclude_current_year and end == current:
        end -= 1
    if end - start + 1 > _MAX_YEARS:
        if query.start_year is not None:
            raise DiscoveryRangeError(f"Choose at most {_MAX_YEARS} search years.")
        start = end - _MAX_YEARS + 1
    return range(end, start - 1, -1)


def _branch(year: int, month: int) -> SearchFilterBranch:
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC)
    return SearchFilterBranch(takenAt=TakenAt(gte=start - _WINDOW, lt=end + _WINDOW))


def _excluded(engine: Engine, user_id: int, ids: tuple[UUID, ...]) -> set[UUID]:
    with engine.connect() as db:
        return {
            asset_id
            for batch in batched(ids, 250, strict=False)
            for asset_id in db.scalars(
                select(exclusions.c.asset_id).where(
                    exclusions.c.user_id == user_id, exclusions.c.asset_id.in_(batch)
                )
            )
        }


def _item(asset: Asset) -> DiscoveryItem:
    return DiscoveryItem(
        id=asset.id,
        owner_id=asset.owner_id,
        local_date_time=asset.local_date_time,
        year=asset.local_date_time.year,
        people=tuple(DiscoveredPerson(p.id, p.name, p.is_hidden) for p in (asset.people or ())),
        checksum=asset.checksum,
        duplicate_id=asset.duplicate_id,
        is_edited=asset.is_edited,
        width=asset.width,
        height=asset.height,
        thumbhash=asset.thumbhash,
        is_favorite=asset.is_favorite,
    )


def _wall_time(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


def moment_keepers(
    items: list[DiscoveryItem],
    minutes: MomentMinutes,
    *,
    existing: Mapping[UUID, bool] | None = None,
) -> set[UUID]:
    """Keep existing choices and pick one new photo per unoccupied moment."""
    previous = existing if existing is not None else {}
    keepers = {item.id for item in items if previous.get(item.id)}
    if not minutes:
        return keepers | {item.id for item in items if item.id not in previous}

    def quality(item: DiscoveryItem) -> tuple[bool, bool, int]:
        return item.is_favorite, item.is_edited, (item.width or 0) * (item.height or 0)

    gap = timedelta(minutes=minutes)
    start: datetime | None = None
    keeper: DiscoveryItem | None = None
    occupied = False
    for item in sorted(items, key=lambda item: (_wall_time(item.local_date_time), item.id)):
        date = _wall_time(item.local_date_time)
        if start is None or date - start > gap:
            if keeper is not None and not occupied:
                keepers.add(keeper.id)
            start = date
            keeper = None
            occupied = False
        if item.id in previous:
            occupied |= previous[item.id]
        elif keeper is None or quality(item) > quality(keeper):
            keeper = item
    if keeper is not None and not occupied:
        keepers.add(keeper.id)
    return keepers


async def discover_month(
    query: DiscoveryQuery,
    settings: Settings,
    client: ImmichClient,
    engine: Engine,
    *,
    max_results: int | None = None,
    preferred_assets: frozenset[UUID] = frozenset(),
    clock: Callable[[], datetime] = _utc_now,
) -> DiscoveryResult:
    """Return bounded newest-first results. The caller supplies the authenticated user ID."""
    result_cap = settings.discovery_max_results if max_results is None else max_results
    if not 1 <= result_cap <= settings.discovery_max_results:
        raise ValueError("Result limit must be between 1 and the configured maximum.")
    # Small result caps still need room for selective filters. The settings
    # ceiling bounds the scan at 120,000 rows. Short pages cannot evade its
    # corresponding request budget.
    scan_cap = max(_MIN_SCAN_BUDGET, 12 * result_cap)
    page_cap = (scan_cap + _PAGE_SIZE - 1) // _PAGE_SIZE

    now = clock()
    if now.utcoffset() is None:
        raise ValueError("Discovery clock must supply an aware datetime.")
    local_now = now.astimezone(settings.tzinfo)
    month = query.month or local_now.month
    years = _years(query, local_now.year)
    if not years:
        return DiscoveryResult()

    await require_immich_identity(client, engine)

    search_filter = SearchFilter(
        personIds=PersonIds(any=tuple(dict.fromkeys(query.person_ids))),
        **{"or": tuple(_branch(year, month) for year in years)},
    )
    latest = _wall_time(now.astimezone(UTC) + _WINDOW)
    kept: list[DiscoveryItem] = []
    seen: set[UUID] = set()
    stacks: dict[UUID, int] = {}
    duplicate_groups: dict[UUID, int] = {}
    duplicates = unexpected = unusable = outside = excluded = scanned = pages = 0
    stop_reason: DiscoveryStopReason = "complete"
    async for page in client.iter_search_pages(search_filter, size=_PAGE_SIZE, newest_first=True):
        pages += 1
        remaining = scan_cap - scanned
        candidates: list[Asset] = []
        for asset in page.items[:remaining]:
            scanned += 1
            if asset.id in seen:
                duplicates += 1
                continue
            seen.add(asset.id)
            if asset.type != "IMAGE" or asset.visibility != "timeline" or asset.is_trashed:
                unexpected += 1
                continue
            date = asset.local_date_time
            if date.year < _MIN_YEAR or _wall_time(date) > latest:
                unusable += 1
                continue
            if date.month != month or date.year not in years:
                outside += 1
                continue
            candidates.append(asset)

        if candidates:
            blocked = await asyncio.to_thread(
                _excluded, engine, query.user_id, tuple(asset.id for asset in candidates)
            )
            for asset in candidates:
                if asset.id in blocked:
                    excluded += 1
                    continue
                stack_id = asset.stack.id if asset.stack else None
                matches = {
                    index
                    for index in (
                        stacks.get(stack_id) if stack_id is not None else None,
                        duplicate_groups.get(asset.duplicate_id)
                        if asset.duplicate_id is not None
                        else None,
                    )
                    if index is not None
                }
                if matches:
                    duplicates += 1
                    if len(matches) != 1 or asset.id not in preferred_assets:
                        continue
                    (index,) = matches
                    if kept[index].id in preferred_assets:
                        continue
                    # Keep a matching photo already in the run as the group representative.
                    kept[index] = _item(asset)
                else:
                    if len(kept) == result_cap:
                        stop_reason = "result_cap"
                        continue
                    index = len(kept)
                    kept.append(_item(asset))
                if stack_id is not None:
                    stacks[stack_id] = index
                if asset.duplicate_id is not None:
                    duplicate_groups[asset.duplicate_id] = index

        more = page.next_cursor is not None
        if more and len(kept) >= result_cap:
            stop_reason = "result_cap"
        if stop_reason == "complete":
            if len(page.items) > remaining or (more and scanned >= scan_cap):
                stop_reason = "scan_cap"
            elif more and pages >= page_cap:
                stop_reason = "page_cap"
        if stop_reason != "complete":
            break

    kept.sort(key=lambda item: _wall_time(item.local_date_time), reverse=True)
    return DiscoveryResult(
        tuple(kept), duplicates, unexpected, unusable, outside, excluded, stop_reason
    )
