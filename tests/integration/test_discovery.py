import asyncio
import json
import socket
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.engine import Engine

from app.config import load_settings
from app.database import create_database_engine, initialize_database
from app.database.schema import exclusions, instance, users
from app.services import discovery
from app.services.discovery import DiscoveryIdentityError, DiscoveryQuery, DiscoveryRangeError
from app.services.immich import ImmichClient, ImmichSchemaError, SearchFilter

_ACCOUNT = UUID("3f2b8c1e-5d4a-4b7e-9c2f-1a6d8e0b4c71")
_PARTNER = UUID("a9e04d6b-2c3f-4e18-8b5a-7d1c9f3e2a60")
_NOW = datetime(2026, 3, 31, 23, 30, tzinfo=UTC)


def _id(number: int) -> UUID:
    return UUID(int=number, version=4)


def _asset(number: int, date: str, **overrides: object) -> dict[str, object]:
    return {
        "id": str(_id(number)),
        "ownerId": str(_PARTNER),
        "type": "IMAGE",
        "visibility": "timeline",
        "isTrashed": False,
        "localDateTime": date,
        "fileCreatedAt": date,
        "checksum": "synthetic-checksum",
        "isEdited": True,
        "width": 120,
        "height": 80,
        "duration": None,
        "thumbhash": None,
        "duplicateId": None,
        "people": [{"id": str(_id(103)), "name": "Synthetic Person", "isHidden": False}],
    } | overrides


@pytest.fixture(autouse=True)
def sandbox_thread_wakeup(monkeypatch: pytest.MonkeyPatch) -> None:
    left, right = socket.socketpair()
    with left, right:
        try:
            left.send(b"x")
        except PermissionError:

            async def inline[**P, T](fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
                return fn(*args, **kwargs)

            monkeypatch.setattr(asyncio, "to_thread", inline)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    initialize_database(tmp_path)
    database = create_database_engine(tmp_path)
    try:
        yield database
    finally:
        database.dispose()


def _save(engine: Engine, account: UUID = _ACCOUNT) -> None:
    with engine.begin() as db:
        db.execute(
            instance.insert().values(id=1, immich_user_id=account, last_seen_version="3.4.2")
        )


def _query(**values: object) -> DiscoveryQuery:
    return DiscoveryQuery.model_validate(
        {"user_id": 1, "person_ids": [_id(102), _id(103)]} | values
    )


class Server:
    def __init__(self, *pages: list[dict[str, object]], account: UUID = _ACCOUNT) -> None:
        self.pages = pages
        self.account = account
        self.paths: list[str] = []
        self.searches: list[dict[str, object]] = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.paths.append(path)
        if path == "/api/users/me":
            return httpx.Response(200, json={"id": str(self.account), "isAdmin": False})
        if path == "/api/server/version":
            return httpx.Response(
                200, json={"major": 3, "minor": 4, "patch": 2, "prerelease": None}
            )
        assert path == "/api/search/metadata" and request.method == "POST"
        incoming = json.loads(request.content)
        index = len(self.searches)
        assert incoming.get("cursor") == (str(index) if index else None)
        self.searches.append(incoming)
        next_cursor = str(index + 1) if index + 1 < len(self.pages) else None
        return httpx.Response(
            200,
            json={
                "assets": {"items": self.pages[index], "nextCursor": next_cursor, "nextPage": None}
            },
        )

    def run(
        self, engine: Engine, query: DiscoveryQuery, *, timezone: str = "UTC", cap: int = 2000
    ) -> discovery.DiscoveryResult:
        settings = load_settings(
            immich_url="https://immich.example.invalid",
            immich_api_key="synthetic-key",
            timezone=timezone,
            discovery_max_results=cap,
        )

        async def run() -> discovery.DiscoveryResult:
            async with ImmichClient(
                settings, transport=httpx.MockTransport(self.respond)
            ) as client:
                return await discovery.discover_month(
                    query, settings, client, engine, clock=lambda: _NOW
                )

        return asyncio.run(run())


def test_search_shape_and_leap_year(engine: Engine) -> None:
    _save(engine)
    server = Server([_asset(1, "2024-02-29T23:30:00+14:00", duplicateId=str(_id(999)))], [])
    result = server.run(engine, _query(month=2, start_year=2023, end_year=2024))
    assert server.paths == [
        "/api/users/me",
        "/api/server/version",
        "/api/search/metadata",
        "/api/search/metadata",
    ]
    first, second = server.searches
    assert first["filter"] == {
        "type": {"eq": "IMAGE"},
        "visibility": {"eq": "timeline"},
        "trashedAt": {"eq": None},
        "personIds": {"any": [str(_id(102)), str(_id(103))]},
        "or": [
            {"takenAt": {"gte": "2024-01-31T10:00:00Z", "lt": "2024-03-01T14:00:00Z"}},
            {"takenAt": {"gte": "2023-01-31T10:00:00Z", "lt": "2023-03-01T14:00:00Z"}},
        ],
    }
    assert second == first | {"cursor": "1"}
    (item,) = result.items
    assert item.year == 2024 and item.owner_id == _PARTNER
    assert tuple(person.id for person in item.people) == (_id(103),)
    assert item.id == _id(1) and item.duplicate_id == _id(999) and item.is_edited
    assert (item.width, item.height, item.thumbhash, item.checksum) == (
        120,
        80,
        None,
        "synthetic-checksum",
    )


@pytest.mark.parametrize(
    ("month", "inside", "outside"),
    [
        (12, "2024-12-31T23:30:00-12:00", "2025-01-01T00:30:00-12:00"),
        (12, "2024-12-31T23:30:00+14:00", "2025-01-01T00:30:00+14:00"),
        (3, "2024-03-31T23:30:00+02:00", "2024-04-01T00:30:00+02:00"),
        (10, "2024-10-31T23:30:00+01:00", "2024-11-01T00:30:00+01:00"),
    ],
)
def test_wall_clock_boundaries(engine: Engine, month: int, inside: str, outside: str) -> None:
    _save(engine)
    same_month_wrong_year = str(2023) + inside[4:]
    result = Server([_asset(1, inside), _asset(2, outside), _asset(3, same_month_wrong_year)]).run(
        engine, _query(month=month, start_year=2024, end_year=2024), timezone="Europe/Oslo"
    )
    assert [item.id for item in result.items] == [_id(1)]
    assert result.outside_month == 2


def test_default_month_and_all_years(engine: Engine) -> None:
    _save(engine)
    server = Server([_asset(1, "2025-04-01T12:00:00Z"), _asset(2, "2025-03-31T12:00:00Z")])
    result = server.run(engine, _query(), timezone="Europe/Oslo")
    assert [item.id for item in result.items] == [_id(1)]
    filters = server.searches[0]["filter"]
    assert isinstance(filters, dict)
    branches = filters["or"]
    assert len(branches) == 126
    assert branches[-1]["takenAt"]["gte"] == "1900-03-31T10:00:00Z"
    current = _query(month=3, start_year=2026, end_year=2026)
    assert not Server().run(engine, current).items
    assert (
        Server([_asset(3, "2026-03-01T12:00:00Z")])
        .run(engine, current.model_copy(update={"exclude_current_year": False}))
        .items
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"month": 0},
        {"month": 13},
        {"user_id": 0},
        {"person_ids": []},
        {"person_ids": [_id(i) for i in range(26)]},
        {"start_year": 1899},
    ],
)
def test_invalid_input(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _query(**fields)


@pytest.mark.parametrize("fields", [{"start_year": 2025, "end_year": 2024}, {"end_year": 2027}])
def test_invalid_year_range(engine: Engine, fields: dict[str, object]) -> None:
    with pytest.raises(DiscoveryRangeError):
        Server().run(engine, _query(**fields))


def test_identity_checked_before_search(engine: Engine) -> None:
    server = Server([])
    with pytest.raises(DiscoveryIdentityError, match="connection check"):
        server.run(engine, _query())
    assert not server.searches

    _save(engine)
    changed = Server([], account=_PARTNER)
    with pytest.raises(DiscoveryIdentityError, match="account changed"):
        changed.run(engine, _query())
    assert changed.paths == ["/api/users/me"]

    server.run(engine, _query())
    server.searches.clear()
    server.run(engine, _query())
    assert server.paths.count("/api/users/me") == 2


def test_filters_and_per_user_exclusions(engine: Engine, caplog: pytest.LogCaptureFixture) -> None:
    _save(engine)
    with engine.begin() as db:
        for user_id in (1, 2):
            db.execute(
                users.insert().values(
                    id=user_id,
                    username=str(user_id),
                    username_key=str(user_id),
                    password_hash="synthetic-hash",  # noqa: S106 - fixture placeholder
                    role="user",
                )
            )
        db.execute(exclusions.insert().values(user_id=1, asset_id=_id(1)))

    valid = _asset(1, "2026-03-03T12:00:00Z")
    newest = _asset(2, "2026-03-05T12:00:00Z")
    older = _asset(3, "2025-03-01T00:00:00Z")
    unexpected = [
        _asset(10, "2026-03-01T00:00:00Z", type="VIDEO"),
        _asset(11, "2026-03-01T00:00:00Z", visibility="archive"),
        _asset(12, "2026-03-01T00:00:00Z", visibility="hidden"),
        _asset(13, "2026-03-01T00:00:00Z", visibility="locked"),
        _asset(14, "2026-03-01T00:00:00Z", isTrashed=True),
    ]
    unusable = [_asset(15, "1899-03-01T00:00:00Z"), _asset(16, "2026-04-01T14:00:00Z")]
    pages = ([valid, older, *unexpected, *unusable], [valid, newest])
    query = _query(month=3, start_year=2025, exclude_current_year=False)
    first = Server(*pages).run(engine, query)
    second = Server(*pages).run(engine, query.model_copy(update={"user_id": 2}))
    assert [item.id for item in first.items] == [_id(2), _id(3)]
    assert [item.id for item in second.items] == [_id(2), _id(1), _id(3)]
    assert (first.duplicates, first.unexpected, first.unusable_capture_date, first.excluded) == (
        1,
        5,
        2,
        1,
    )
    assert second.excluded == 0
    for private in ("Synthetic Person", "synthetic-checksum", str(_id(1))):
        assert private not in caplog.text + repr(first)


def test_configured_result_cap_distinguishes_complete_and_stops_pages(engine: Engine) -> None:
    _save(engine)
    valid = _asset(1, "2025-03-01T12:00:00Z")
    query = _query(month=3)
    server = Server([valid], [valid])
    limited = server.run(engine, query, cap=1)
    assert limited.stop_reason == "result_cap" and limited.truncated
    assert len(limited.items) == len(server.searches) == 1
    one_page = Server([valid]).run(engine, query, cap=1)
    assert one_page.stop_reason == "complete" and not one_page.truncated
    overflow = Server([valid, _asset(2, "2025-03-01T12:00:00Z")]).run(engine, query, cap=1)
    assert overflow.stop_reason == "result_cap" and len(overflow.items) == 1
    assert discovery.discovery_limit_message(one_page) is None
    assert "1 matching photo." in (discovery.discovery_limit_message(limited) or "")
    large = replace(limited, items=limited.items * 2000)
    assert "2,000 matching photos." in (discovery.discovery_limit_message(large) or "")


def test_scan_and_page_caps_have_distinct_reasons(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(engine)
    monkeypatch.setattr(discovery, "_MIN_SCAN_BUDGET", 1)
    query = _query(month=3)
    valid = _asset(1, "2025-03-01T12:00:00Z")
    server = Server([], [valid])
    pages = server.run(engine, query, cap=1)
    assert pages.stop_reason == "page_cap" and len(server.searches) == 1
    rejected = [_asset(i, "2025-04-01T12:00:00Z") for i in range(2, 14)]
    server = Server(rejected, [valid])
    scanned = server.run(engine, query, cap=1)
    assert scanned.stop_reason == "scan_cap" and len(server.searches) == 1
    assert not scanned.items and scanned.outside_month == 12
    assert "asset scan limit" in (discovery.discovery_limit_message(scanned) or "")
    assert "page limit" in (discovery.discovery_limit_message(pages) or "")


def test_duplicates_and_exclusions_do_not_consume_result_slots(engine: Engine) -> None:
    _save(engine)
    with engine.begin() as db:
        db.execute(
            users.insert().values(
                id=1,
                username="Fixture",
                username_key="fixture",
                password_hash="synthetic-hash",  # noqa: S106 - synthetic fixture
                role="user",
            )
        )
        db.execute(exclusions.insert().values(user_id=1, asset_id=_id(1)))
    excluded = _asset(1, "2025-03-01T12:00:00Z")
    first = _asset(2, "2025-03-01T11:00:00Z")
    second = _asset(3, "2025-03-01T10:00:00Z")
    server = Server([excluded, first], [first, second], [])
    result = server.run(engine, _query(month=3), cap=2)
    assert result.stop_reason == "result_cap" and len(server.searches) == 2
    assert [item.id for item in result.items] == [_id(2), _id(3)]
    assert result.duplicates == result.excluded == 1


def test_client_rejects_absent_capture_date_and_nested_or(engine: Engine) -> None:
    _save(engine)
    asset = _asset(1, "2025-03-01T12:00:00Z")
    del asset["localDateTime"]
    with pytest.raises(ImmichSchemaError):
        Server([asset]).run(engine, _query(month=3))
    branch = {"takenAt": {"gte": "2025-03-01T00:00:00Z", "lt": "2025-04-01T00:00:00Z"}}
    with pytest.raises(ValidationError, match="extra_forbidden"):
        SearchFilter.model_validate({"or": [branch | {"or": [branch]}]})


def test_search_collapses_stacks_and_duplicate_groups_across_pages(engine: Engine) -> None:
    _save(engine)
    stack = {"id": str(_id(301)), "assetCount": 2, "primaryAssetId": str(_id(1))}
    group = str(_id(302))
    server = Server(
        [
            _asset(1, "2024-02-05T10:00:00Z", stack=stack),
            _asset(2, "2024-02-04T10:00:00Z", duplicateId=group),
        ],
        [
            _asset(3, "2024-02-03T10:00:00Z", stack=stack),
            _asset(4, "2024-02-02T10:00:00Z", duplicateId=group),
            _asset(5, "2024-02-01T10:00:00Z"),
        ],
    )
    result = server.run(engine, _query(month=2))
    assert [item.id for item in result.items] == [_id(1), _id(2), _id(5)]
    assert result.duplicates == 2
