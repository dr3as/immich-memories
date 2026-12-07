from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from pathlib import Path
from ssl import SSLContext
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError

from app.config import load_settings
from app.services.immich import (
    ImmichAuthenticationError,
    ImmichClient,
    ImmichConfigurationError,
    ImmichError,
    ImmichNotFoundError,
    ImmichRedirectError,
    ImmichResponseTooLargeError,
    ImmichSchemaError,
    ImmichUnavailableError,
    ImmichUnsupportedVersionError,
    SearchFilter,
    TakenAt,
)

_FIXTURES = Path(__file__).parents[1] / "fixtures" / "immich"
_ID = "3f2b8c1e-5d4a-4b7e-9c2f-1a6d8e0b4c71"
_KEY = "synthetic-immich-key"


def _fixture(version: str, name: str) -> dict[str, Any]:
    value: dict[str, Any] = json.loads((_FIXTURES / version / f"{name}.json").read_bytes())
    return value


def _client(
    handler: Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]],
    **settings: Any,
) -> ImmichClient:
    return ImmichClient(
        load_settings(
            **(
                {"immich_url": "https://immich.example.invalid/prefix", "immich_api_key": _KEY}
                | settings
            )
        ),
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize(("release", "feature"), [("3.2.0", None), ("3.4.2", 1)])
def test_public_operations_are_keyless(release: str, feature: int | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "immich.example.invalid"
        assert "x-api-key" not in request.headers
        if request.url.path == "/prefix/api/server/ping":
            return httpx.Response(200, json={"res": "pong"})
        assert request.url.path == "/prefix/api/server/version"
        return httpx.Response(200, json=_fixture(release, "version"))

    async def run() -> None:
        async with _client(handler) as client:
            assert (await client.ping()).res == "pong"
            version = await client.require_supported_version()
            assert version.supported
            assert version.feature_level == feature

    asyncio.run(run())


def test_old_version_prevents_search() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/server/version")
        return httpx.Response(200, json={"major": 3, "minor": 1, "patch": 9, "prerelease": None})

    async def run() -> None:
        async with _client(handler) as client:
            assert not (await client.server_version()).supported
            with pytest.raises(ImmichUnsupportedVersionError):
                await anext(client.iter_search_pages(SearchFilter()))

    asyncio.run(run())


def test_search_paginates_until_null() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/server/version"):
            return httpx.Response(200, json=_fixture("3.2.0", "version"))
        assert request.url.path == "/prefix/api/search/metadata"
        assert request.method == "POST"
        assert request.headers["x-api-key"] == _KEY
        requests.append(json.loads(request.content))
        version = ("3.2.0", "3.4.2")[len(requests) - 1]
        return httpx.Response(200, json=_fixture(version, "search"))

    async def run() -> None:
        search = SearchFilter.model_validate(
            {
                "personIds": {"any": [_ID]},
                "or": [{"takenAt": {"gte": "2025-11-30T10:00:00Z", "lt": "2026-01-01T14:00:00Z"}}],
            }
        )
        async with _client(handler) as client:
            pages = [page async for page in client.iter_search_pages(search, size=1000)]
        assert len(pages) == 2
        assert pages[0].items[0].width is None
        assert pages[0].items[0].original_mime_type is None
        assert pages[1].items[0].width == 640
        assert pages[1].items[0].duration == 1200
        assert pages[1].next_cursor is None
        assert requests[1] == requests[0] | {"cursor": "synthetic-page-2"}
        assert "cursor" not in requests[0]
        assert requests[0]["filter"] == {
            "type": {"eq": "IMAGE"},
            "visibility": {"eq": "timeline"},
            "trashedAt": {"eq": None},
            "personIds": {"any": [_ID]},
            "or": [{"takenAt": {"gte": "2025-11-30T10:00:00Z", "lt": "2026-01-01T14:00:00Z"}}],
        }

    asyncio.run(run())


@pytest.mark.parametrize("missing", ["nextCursor", "nextPage", "width", "duration", "thumbhash"])
def test_search_requires_nullable_fields(missing: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/server/version"):
            return httpx.Response(200, json=_fixture("3.2.0", "version"))
        data = _fixture("3.2.0", "search")
        target = data["assets"] if missing.startswith("next") else data["assets"]["items"][0]
        del target[missing]
        return httpx.Response(200, json=data)

    async def run() -> None:
        async with _client(handler) as client:
            with pytest.raises(ImmichSchemaError):
                await anext(client.iter_search_pages(SearchFilter()))

    asyncio.run(run())


def test_repeated_cursor_fails() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/server/version"):
            return httpx.Response(200, json=_fixture("3.2.0", "version"))
        return httpx.Response(200, json=_fixture("3.2.0", "search"))

    async def run() -> None:
        async with _client(handler) as client:
            pages = client.iter_search_pages(SearchFilter())
            assert (await anext(pages)).next_cursor == "synthetic-page-2"
            with pytest.raises(ImmichSchemaError, match="cursor did not advance"):
                await anext(pages)

    asyncio.run(run())


def test_people_paginates_without_optional_flag() -> None:
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/prefix/api/people"
        assert request.headers["x-api-key"] == _KEY
        assert request.url.params["withHidden"] == "false"
        called.append(request.url.params["page"])
        people = (
            [{"id": _ID, "name": "Fixture person", "isHidden": False}] if len(called) == 1 else []
        )
        return httpx.Response(200, json={"people": people, "total": 1, "hidden": 0})

    async def run() -> None:
        async with _client(handler) as client:
            people = [person async for person in client.iter_people(size=1)]
        assert [person.id for person in people] == [UUID(_ID)]
        assert called == ["1", "2"]

    asyncio.run(run())


def test_remaining_typed_methods() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == _KEY
        assert request.method == "GET"
        match request.url.path.removeprefix("/prefix/api"):
            case "/api-keys/me":
                return httpx.Response(200, json={"permissions": ["asset.read"], "ignored": _KEY})
            case "/users/me":
                return httpx.Response(200, json={"id": _ID, "isAdmin": False})
            case path if path == f"/assets/{_ID}":
                return httpx.Response(200, json=_fixture("3.2.0", "search")["assets"]["items"][0])
            case path if path == f"/assets/{_ID}/thumbnail":
                assert request.url.params["size"] == "preview"
                return httpx.Response(
                    200, content=b"synthetic media", headers={"content-type": "image/jpeg"}
                )
            case path if path == f"/assets/{_ID}/original":
                assert request.url.params["edited"] == "true"
            case path:
                assert path == f"/people/{_ID}/thumbnail"
                return httpx.Response(
                    200, content=b"synthetic media", headers={"content-type": "image/webp"}
                )
        return httpx.Response(200, content=b"synthetic media")

    async def run() -> None:
        async with _client(handler) as client:
            assert (await client.api_key_info()).permissions == ["asset.read"]
            assert (await client.current_user()).id == UUID(_ID)
            assert (await client.asset_info(_ID)).id == UUID(_ID)
            preview = await client.asset_thumbnail(_ID, size="preview")
            assert preview.content == b"synthetic media"
            assert preview.content_type == "image/jpeg"
            person_thumbnail = await client.person_thumbnail(_ID)
            assert person_thumbnail.content == b"synthetic media"
            assert person_thumbnail.content_type == "image/webp"
            assert await client.download_original(_ID, edited=True) == b"synthetic media"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (302, ImmichRedirectError),
        (304, ImmichRedirectError),
        (401, ImmichAuthenticationError),
        (403, ImmichAuthenticationError),
        (404, ImmichNotFoundError),
        (500, ImmichUnavailableError),
    ],
)
def test_non_retryable_status(status: int, error: type[ImmichError]) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(status, headers={"Location": "https://elsewhere.example.invalid"})

    async def run() -> None:
        async with _client(handler) as client:
            with pytest.raises(error):
                await client.current_user()
        assert calls == ["immich.example.invalid"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure",
    [
        429,
        502,
        503,
        504,
        httpx.ConnectError,
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
    ],
)
def test_retry_then_success(
    failure: int | type[httpx.TransportError], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.extensions["timeout"]["connect"] == 5
        if calls == 2:
            return httpx.Response(200, json={"id": _ID, "isAdmin": False})
        if not isinstance(failure, int):
            raise failure("synthetic transport failure")
        return httpx.Response(failure, headers={"Retry-After": "10000"} if failure == 429 else {})

    async def run() -> None:
        async with _client(handler) as client:
            assert (await client.current_user()).id == UUID(_ID)

    asyncio.run(run())
    assert calls == 2
    assert len(delays) == 1
    if failure == 429:
        assert delays == [15]
    else:
        assert 0.25 <= delays[0] <= 0.5


@pytest.mark.parametrize("timeout", [False, True])
def test_retry_exhaustion_and_backoff(timeout: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr("app.services.immich._JITTER.uniform", lambda _a, _b: 1.0)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if timeout:
            raise httpx.ReadTimeout("synthetic timeout")
        return httpx.Response(503)

    async def run() -> None:
        async with _client(handler) as client:
            with pytest.raises(ImmichUnavailableError, match="after retries"):
                await client.current_user()

    asyncio.run(run())
    assert calls == 3
    assert delays == [0.5, 1.0]


def test_concurrent_requests_are_bounded() -> None:
    async def run() -> None:
        active = 0
        peak = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return httpx.Response(200, json={"id": _ID, "isAdmin": False})

        async with _client(handler) as client:
            await asyncio.gather(*(client.current_user() for _ in range(12)))
        assert peak == 4

    asyncio.run(run())


@pytest.mark.parametrize("declared", [False, True])
def test_oversized_download_aborts_stream(declared: bool) -> None:
    class Stream(httpx.AsyncByteStream):
        chunks = 0
        closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(3):
                self.chunks += 1
                yield b"abcd"

        async def aclose(self) -> None:
            self.closed = True

    stream = Stream()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept-encoding"] == "identity"
        headers = {"Content-Length": "12"} if declared else {}
        return httpx.Response(200, headers=headers, stream=stream)

    async def run() -> None:
        async with _client(handler, immich_max_download_bytes=5) as client:
            with pytest.raises(ImmichResponseTooLargeError):
                await client.download_original(_ID, edited=False)

    asyncio.run(run())
    assert stream.closed
    assert stream.chunks == (0 if declared else 2)


def test_invalid_ca_is_sanitized() -> None:
    with pytest.raises(ImmichConfigurationError) as error:
        ImmichClient(
            load_settings(
                immich_url="https://immich.example.invalid", immich_ca_bundle=f"/nonexistent/{_KEY}"
            )
        )
    assert _KEY not in str(error.value)
    assert error.value.__context__ is None


def test_ca_bundle_keeps_tls_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    paths: list[str] = []

    def load(context: SSLContext, *, cafile: str) -> None:
        import ssl

        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname
        paths.append(cafile)

    monkeypatch.setattr(SSLContext, "load_verify_locations", load)

    async def run() -> None:
        async with _client(lambda _request: httpx.Response(200), immich_ca_bundle="/fixture.pem"):
            pass

    asyncio.run(run())
    assert paths == ["/fixture.pem"]


def test_api_key_absent_from_errors_logs_and_reprs(caplog: pytest.LogCaptureFixture) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers["x-api-key"] == _KEY
        logging.getLogger("httpcore.http11").debug("upstream echoed %s", _KEY)
        if calls == 1:
            return httpx.Response(200, json={"id": _KEY})
        raise httpx.RemoteProtocolError(_KEY, request=request)

    async def run() -> None:
        async with _client(handler) as client:
            assert _KEY not in repr(client)
            for error_type in (ImmichSchemaError, ImmichUnavailableError):
                with pytest.raises(error_type) as error:
                    await client.current_user()
                assert _KEY not in str(error.value)
                assert _KEY not in repr(error.value)
                assert error.value.__context__ is None

    caplog.set_level(logging.DEBUG)
    asyncio.run(run())
    assert _KEY not in caplog.text


@pytest.mark.parametrize("error", [httpx.UnsupportedProtocol, httpx.ProxyError])
def test_permanent_transport_failure_is_not_retried(error: type[httpx.TransportError]) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise error("synthetic transport failure", request=request)

    async def run() -> None:
        async with _client(handler) as client:
            with pytest.raises(ImmichUnavailableError):
                await client.current_user()

    asyncio.run(run())
    assert calls == 1


def test_media_uses_longer_attempt_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    deadlines: list[float | None] = []
    real_timeout = asyncio.timeout

    def timeout(delay: float | None) -> asyncio.Timeout:
        deadlines.append(delay)
        return real_timeout(delay)

    monkeypatch.setattr(asyncio, "timeout", timeout)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"]["read"] == 15
        if request.url.path.endswith("/original"):
            assert "edited" not in request.url.params
            return httpx.Response(200, content=b"synthetic media")
        return httpx.Response(200, json={"id": _ID, "isAdmin": False})

    async def run() -> None:
        async with _client(handler) as client:
            await client.current_user()
            await client.download_original(_ID, edited=False)

    asyncio.run(run())
    assert deadlines == [45, 300]


def test_version_cache_rechecks_at_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    requests = 0
    monkeypatch.setattr("app.services.immich.monotonic", lambda: now)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        assert request.url.path.endswith("/server/version")
        assert "x-api-key" not in request.headers
        requests += 1
        data = _fixture("3.2.0", "version")
        if requests > 1:
            data["minor"] = 1
        return httpx.Response(200, json=data)

    async def run() -> None:
        nonlocal now
        async with _client(handler) as client:
            assert (await client.server_version()).supported
            now += 59
            assert (await client.require_supported_version()).supported
            assert requests == 1
            now += 1
            with pytest.raises(ImmichUnsupportedVersionError):
                await client.require_supported_version()
            assert requests == 2
            with pytest.raises(ImmichUnsupportedVersionError):
                await client.require_supported_version()
            assert requests == 2

    asyncio.run(run())


@pytest.mark.parametrize("upper", ["2025-12-01T13:00:00+01:00", "2025-12-01T11:00:00Z"])
def test_taken_at_requires_an_increasing_interval(upper: str) -> None:
    with pytest.raises(ValidationError, match="gte must be earlier"):
        TakenAt.model_validate({"gte": "2025-12-01T12:00:00Z", "lt": upper})
