"""The application's read-only HTTP boundary to Immich."""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import AsyncIterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from random import SystemRandom
from time import monotonic
from types import MappingProxyType, TracebackType
from typing import Annotated, Literal, Self
from uuid import UUID

import httpx
from pydantic import (
    UUID4,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NonNegativeInt,
    ValidationError,
    model_validator,
)

from app.config import Settings

# Values indicate whether the operation requires a key. All entries are read-only.
OPERATIONS = MappingProxyType(
    {
        ("GET", "/api/server/ping"): False,
        ("GET", "/api/server/version"): False,
        ("GET", "/api/api-keys/me"): True,
        ("GET", "/api/users/me"): True,
        ("GET", "/api/people"): True,
        ("GET", "/api/people/{id}/thumbnail"): True,
        ("POST", "/api/search/metadata"): True,
        ("GET", "/api/assets/{id}"): True,
        ("GET", "/api/assets/{id}/thumbnail"): True,
        ("GET", "/api/assets/{id}/original"): True,
    }
)

MINIMUM_VERSION = (3, 2, 0)
_CONCURRENCY = 4
_ATTEMPTS = 3
_JITTER = SystemRandom()
_TIMEOUT = httpx.Timeout(15, connect=5, pool=5)
_JSON_ATTEMPT_SECONDS = 45
_MEDIA_ATTEMPT_SECONDS = 300
_VERSION_TTL_SECONDS = 60
_MAX_RETRY_AFTER = 15
_MAX_JSON_BYTES = 16 * 1024 * 1024
_RETRY_STATUSES = frozenset({429, 502, 503, 504})
ThumbnailSize = Literal["thumbnail", "preview"]

# HTTPX can log URLs and status text. HTTP Core can log response headers at debug
# level. Scope the suppression to this client's I/O, even when debug is enabled.
_immich_io: ContextVar[bool] = ContextVar("immich_io", default=False)


class _SuppressImmichWireLogs(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _immich_io.get()


_wire_log_filter = _SuppressImmichWireLogs()
for _logger_name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2"):
    logging.getLogger(_logger_name).addFilter(_wire_log_filter)


class ImmichError(Exception):
    """Base class for errors safe to report to callers."""


class ImmichConfigurationError(ImmichError):
    pass


class ImmichTLSConfigurationError(ImmichConfigurationError):
    pass


class ImmichOperationError(ImmichError):
    pass


class ImmichAuthenticationError(ImmichError):
    pass


class ImmichNotFoundError(ImmichError):
    pass


class ImmichUnsupportedVersionError(ImmichError):
    pass


class ImmichSchemaError(ImmichError):
    pass


class ImmichUnavailableError(ImmichError):
    pass


class ImmichTimeoutError(ImmichUnavailableError):
    pass


class ImmichConnectionError(ImmichUnavailableError):
    pass


class ImmichTLSError(ImmichUnavailableError):
    pass


class ImmichRedirectError(ImmichError):
    pass


class ImmichResponseTooLargeError(ImmichError):
    pass


class ImmichResponseError(ImmichError):
    pass


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, hide_input_in_errors=True)


def _reject_explicit_null(value: object) -> object:
    if value is None:
        raise ValueError("Omit this field instead of using null")
    return value


type _Omissible[T] = Annotated[T | None, BeforeValidator(_reject_explicit_null)]


class Ping(_Response):
    res: Literal["pong"]


class ServerVersion(_Response):
    model_config = ConfigDict(frozen=True)

    major: NonNegativeInt
    minor: NonNegativeInt
    patch: NonNegativeInt
    prerelease: NonNegativeInt | None
    feature_level: _Omissible[NonNegativeInt] = Field(default=None, alias="featureLevel")

    @property
    def supported(self) -> bool:
        version = self.major, self.minor, self.patch
        return version > MINIMUM_VERSION or (version == MINIMUM_VERSION and self.prerelease is None)


class ApiKeyInfo(_Response):
    permissions: list[str] = Field(repr=False)


class CurrentUser(_Response):
    id: UUID
    is_admin: bool = Field(alias="isAdmin")


class Person(_Response):
    id: UUID
    name: str = Field(repr=False)
    is_hidden: bool = Field(alias="isHidden")


class PeoplePage(_Response):
    people: list[Person] = Field(repr=False)
    total: NonNegativeInt
    hidden: NonNegativeInt
    has_next_page: _Omissible[bool] = Field(default=None, alias="hasNextPage")


class AssetStack(_Response):
    id: UUID
    asset_count: NonNegativeInt = Field(alias="assetCount")
    primary_asset_id: UUID = Field(alias="primaryAssetId")


class Asset(_Response):
    id: UUID
    type: Literal["IMAGE", "VIDEO", "AUDIO", "OTHER"]
    visibility: Literal["timeline", "archive", "hidden", "locked"]
    is_trashed: bool = Field(alias="isTrashed")
    local_date_time: AwareDatetime = Field(alias="localDateTime")
    file_created_at: AwareDatetime = Field(alias="fileCreatedAt")
    checksum: str = Field(repr=False)
    is_edited: bool = Field(alias="isEdited")
    is_favorite: bool = Field(default=False, alias="isFavorite")
    owner_id: UUID = Field(alias="ownerId")
    width: NonNegativeInt | None
    height: NonNegativeInt | None
    duration: Annotated[int, Field(ge=0, le=2_147_483_647)] | None
    thumbhash: str | None = Field(repr=False)
    original_mime_type: _Omissible[str] = Field(default=None, alias="originalMimeType", repr=False)
    people: _Omissible[list[Person]] = Field(default=None, repr=False)
    duplicate_id: UUID | None = Field(default=None, alias="duplicateId")
    stack: AssetStack | None = None


class SearchAssetPage(_Response):
    items: list[Asset] = Field(repr=False)
    next_cursor: str | None = Field(alias="nextCursor", repr=False)
    next_page: str | None = Field(alias="nextPage", repr=False)


class SearchPage(_Response):
    assets: SearchAssetPage


class _Filter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ImageOnly(_Filter):
    eq: Literal["IMAGE"] = "IMAGE"


class TimelineOnly(_Filter):
    eq: Literal["timeline"] = "timeline"


class NotTrashed(_Filter):
    eq: None = None


class PersonIds(_Filter):
    any: Annotated[tuple[UUID4, ...], Field(min_length=1)]


class TakenAt(_Filter):
    gte: AwareDatetime
    lt: AwareDatetime

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.gte >= self.lt:
            raise ValueError("takenAt gte must be earlier than lt")
        return self


class SearchFilterBranch(_Filter):
    taken_at: TakenAt = Field(alias="takenAt")


class SearchFilter(_Filter):
    """Photo discovery filter. The caller supplies people and date windows."""

    taken_at: TakenAt | None = Field(
        default=None, alias="takenAt", exclude_if=lambda value: value is None
    )
    any_of: tuple[SearchFilterBranch, ...] | None = Field(
        default=None, alias="or", exclude_if=lambda value: value is None, min_length=1
    )

    type: ImageOnly = Field(default_factory=ImageOnly)
    visibility: TimelineOnly = Field(default_factory=TimelineOnly)
    trashed_at: NotTrashed = Field(default_factory=NotTrashed, alias="trashedAt")
    person_ids: PersonIds | None = Field(
        default=None, alias="personIds", exclude_if=lambda value: value is None
    )


def _transport_failure(error: BaseException) -> type[ImmichUnavailableError]:
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return ImmichTimeoutError
    cause: BaseException | None = error
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, ssl.SSLError):
            return ImmichTLSError
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    if isinstance(error, httpx.ConnectError):
        return ImmichConnectionError
    return ImmichUnavailableError


def _retry_after(value: str | None) -> float:
    if not value:
        return 0
    value = value.strip()
    if value.isascii() and value.isdecimal():
        digits = value.lstrip("0")
        return min(int(digits or "0"), _MAX_RETRY_AFTER) if len(digits) <= 2 else _MAX_RETRY_AFTER
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            return 0
        return min(max((date - datetime.now(UTC)).total_seconds(), 0), _MAX_RETRY_AFTER)
    except (ValueError, OverflowError):
        return 0


def _asset_or_person_id(value: UUID | str) -> UUID:
    try:
        return UUID(str(value))
    except ValueError:
        pass
    raise ImmichOperationError("Expected an asset or person UUID")


async def _read_body(response: httpx.Response, limit: int) -> bytes:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ImmichResponseError("Unexpected Immich content encoding")
    length = response.headers.get("content-length")
    if length is not None and length.isascii() and length.isdecimal():
        digits = length.lstrip("0") or "0"
        ceiling = str(limit)
        if (len(digits), digits) > (len(ceiling), ceiling):
            raise ImmichResponseTooLargeError("Immich response exceeded the byte limit")

    buffer = bytearray()
    async for chunk in response.aiter_bytes():
        if len(chunk) > limit - len(buffer):
            raise ImmichResponseTooLargeError("Immich response exceeded the byte limit")
        buffer.extend(chunk)
    return bytes(buffer)


_RASTER_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})


@dataclass(frozen=True, slots=True, repr=False)
class Thumbnail:
    content: bytes
    content_type: str


@dataclass(frozen=True, slots=True, repr=False)
class _Body:
    content: bytes
    image_type: str = ""


class ImmichClient:
    """Single-origin client. Use it as an async context manager or call aclose()."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        if settings.immich_url is None:
            raise ImmichConfigurationError("An Immich base URL is required")
        self._api_key = settings.immich_api_key
        self._media_limit = settings.immich_max_download_bytes
        self._slots = asyncio.Semaphore(_CONCURRENCY)
        self._version_lock = asyncio.Lock()
        self._checked_version: ServerVersion | None = None
        self._version_expires_at = 0.0
        failure: ImmichConfigurationError
        try:
            tls = ssl.create_default_context()
            if settings.immich_ca_bundle is not None:
                tls.load_verify_locations(cafile=str(settings.immich_ca_bundle))
            self._http = httpx.AsyncClient(
                base_url=settings.immich_url.rstrip("/") + "/",
                timeout=_TIMEOUT,
                follow_redirects=False,
                trust_env=False,
                verify=tls,
                limits=httpx.Limits(max_connections=_CONCURRENCY),
                transport=transport,
            )
        except OSError:
            failure = ImmichTLSConfigurationError("Could not load the Immich CA bundle")
        except (ValueError, httpx.InvalidURL):
            failure = ImmichConfigurationError("Could not configure the Immich URL")
        else:
            return
        raise failure

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(
        self,
        method: str,
        template: str,
        *,
        resource_id: UUID | str | None = None,
        params: dict[str, str | int | bool] | None = None,
        body: dict[str, object] | None = None,
        media: bool = False,
        image_only: bool = False,
    ) -> _Body:
        operation = (method, template)
        if operation not in OPERATIONS:
            raise ImmichOperationError("Immich operation is not allowlisted")
        path = template
        if "{id}" in template:
            if resource_id is None:
                raise ImmichOperationError("An asset or person UUID is required")
            path = template.format(id=_asset_or_person_id(resource_id))

        headers = {b"Accept-Encoding": b"identity"}
        if OPERATIONS[operation]:
            if self._api_key is None:
                raise ImmichConfigurationError("An Immich API key is required")
            key = self._api_key.get_secret_value()
            if not key.isascii():
                raise ImmichConfigurationError("The Immich API key must be ASCII")
            headers[b"x-api-key"] = key.encode("ascii")

        url = self._http.base_url.join(path.lstrip("/"))
        limit = self._media_limit if media else _MAX_JSON_BYTES
        attempt_seconds = _MEDIA_ATTEMPT_SECONDS if media else _JSON_ATTEMPT_SECONDS
        failure: type[ImmichUnavailableError] = ImmichUnavailableError
        for attempt in range(_ATTEMPTS):
            # Explicit Request avoids replaying cookies from upstream.
            request = httpx.Request(method, url, headers=headers, params=params, json=body)
            delay = 0.0
            failure = ImmichUnavailableError
            try:
                async with self._slots, asyncio.timeout(attempt_seconds):
                    result = await self._exchange(request, limit, image_only=image_only)
            except (httpx.UnsupportedProtocol, httpx.ProxyError):
                break
            except (httpx.TransportError, TimeoutError) as exc:
                failure = _transport_failure(exc)
                if failure is ImmichTLSError:
                    break
            except (httpx.HTTPError, httpx.InvalidURL):
                break
            else:
                if isinstance(result, _Body):
                    return result
                delay = result
            if attempt + 1 < _ATTEMPTS:
                jittered = _JITTER.uniform(0.5, 1.0) * 0.5 * 2**attempt
                await asyncio.sleep(max(delay, jittered))
        else:
            raise failure("Immich request failed after retries")
        raise failure("Immich request failed")

    async def _exchange(
        self, request: httpx.Request, limit: int, *, image_only: bool
    ) -> _Body | float:
        token = _immich_io.set(True)
        try:
            response = await self._http.send(request, stream=True)
            try:
                self._http.cookies.clear()
                status = response.status_code
                if status in _RETRY_STATUSES:
                    return _retry_after(response.headers.get("retry-after"))
                self._check_status(status)
                image_type = ""
                if image_only:
                    image_type = response.headers.get("content-type", "").split(";", 1)[0]
                    image_type = image_type.strip().lower()
                    if image_type not in _RASTER_TYPES:
                        raise ImmichResponseError("Immich returned an unsupported image type")
                return _Body(await _read_body(response, limit), image_type)
            finally:
                await response.aclose()
        finally:
            _immich_io.reset(token)

    @staticmethod
    def _check_status(status: int) -> None:
        if 200 <= status < 300:
            return
        if 300 <= status < 400:
            raise ImmichRedirectError("Immich returned a redirect")
        if status in (401, 403):
            raise ImmichAuthenticationError("Immich rejected authentication or permission")
        if status == 404:
            raise ImmichNotFoundError("Immich resource was not found")
        if status >= 500:
            raise ImmichUnavailableError(f"Immich is unavailable (HTTP {status})")
        raise ImmichResponseError(f"Immich rejected the request (HTTP {status})")

    async def _json[Model: _Response](
        self,
        model: type[Model],
        path: str,
        *,
        method: str = "GET",
        resource_id: UUID | str | None = None,
        params: dict[str, str | int | bool] | None = None,
        body: dict[str, object] | None = None,
    ) -> Model:
        data = await self._request(method, path, resource_id=resource_id, params=params, body=body)
        try:
            return model.model_validate_json(data.content)
        except ValidationError:
            pass
        raise ImmichSchemaError(f"Immich response did not match {model.__name__}")

    async def ping(self) -> Ping:
        return await self._json(Ping, "/api/server/ping")

    async def server_version(self) -> ServerVersion:
        async with self._version_lock:
            return await self._refresh_version()

    async def _refresh_version(self) -> ServerVersion:
        version = await self._json(ServerVersion, "/api/server/version")
        self._checked_version = version
        self._version_expires_at = monotonic() + _VERSION_TTL_SECONDS
        return version

    async def require_supported_version(self) -> ServerVersion:
        async with self._version_lock:
            version = self._checked_version
            if version is None or monotonic() >= self._version_expires_at:
                version = await self._refresh_version()
        if not version.supported:
            raise ImmichUnsupportedVersionError("Immich 3.2.0 or newer is required")
        return version

    async def api_key_info(self) -> ApiKeyInfo:
        return await self._json(ApiKeyInfo, "/api/api-keys/me")

    async def current_user(self) -> CurrentUser:
        return await self._json(CurrentUser, "/api/users/me")

    async def people(self, *, page: int = 1, size: int = 1000) -> PeoplePage:
        if page < 1 or not 1 <= size <= 1000:
            raise ImmichOperationError("Invalid Immich people page or size")
        return await self._json(
            PeoplePage, "/api/people", params={"page": page, "size": size, "withHidden": False}
        )

    async def iter_people(self, *, size: int = 1000) -> AsyncIterator[Person]:
        page_number = 1
        while True:
            page = await self.people(page=page_number, size=size)
            for person in page.people:
                yield person
            if page.has_next_page is False or (
                page.has_next_page is None and len(page.people) < size
            ):
                return
            if not page.people:
                raise ImmichSchemaError("Immich people pagination did not advance")
            page_number += 1

    async def person_thumbnail(self, person_id: UUID | str) -> Thumbnail:
        media = await self._request(
            "GET", "/api/people/{id}/thumbnail", resource_id=person_id, media=True, image_only=True
        )
        return Thumbnail(media.content, media.image_type)

    async def iter_search_pages(
        self, search_filter: SearchFilter, *, size: int = 250, newest_first: bool = False
    ) -> AsyncIterator[SearchAssetPage]:
        if not 1 <= size <= 1000:
            raise ImmichOperationError("Invalid Immich search size")
        payload: dict[str, object] = {
            "size": size,
            "withPeople": True,
            "withExif": False,
            "orderBy": {"field": "localDateTime", "direction": "desc" if newest_first else "asc"},
            "filter": search_filter.model_dump(mode="json", by_alias=True),
        }
        await self.require_supported_version()
        seen: set[str] = set()
        while True:
            result = await self._json(
                SearchPage, "/api/search/metadata", method="POST", body=payload
            )
            cursor = result.assets.next_cursor
            if cursor is not None and (not cursor or cursor in seen):
                raise ImmichSchemaError("Immich search cursor did not advance")
            yield result.assets
            if cursor is None:
                return
            seen.add(cursor)
            payload["cursor"] = cursor

    async def asset_info(self, asset_id: UUID | str) -> Asset:
        return await self._json(Asset, "/api/assets/{id}", resource_id=asset_id)

    async def asset_thumbnail(self, asset_id: UUID | str, *, size: ThumbnailSize) -> Thumbnail:
        if size not in ("thumbnail", "preview"):
            raise ImmichOperationError("Invalid Immich thumbnail size")
        media = await self._request(
            "GET",
            "/api/assets/{id}/thumbnail",
            resource_id=asset_id,
            params={"size": size},
            media=True,
            image_only=True,
        )
        return Thumbnail(media.content, media.image_type)

    async def download_original(self, asset_id: UUID | str, *, edited: bool) -> bytes:
        media = await self._request(
            "GET",
            "/api/assets/{id}/original",
            resource_id=asset_id,
            params={"edited": True} if edited else None,
            media=True,
        )
        return media.content
