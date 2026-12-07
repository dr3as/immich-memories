import asyncio
import logging
import socket
import ssl
from collections.abc import Callable
from functools import partial
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import sqlalchemy as sa

from app import check_connection as cli
from app.config import Settings, load_settings
from app.database import create_database_engine, initialize_database
from app.database.schema import instance
from app.main import create_app
from app.services.connection import (
    REQUIRED_PERMISSIONS,
    ConnectionReport,
    Finding,
    Status,
    check_connection,
    log_report,
)
from app.services.immich import ImmichClient

_KEY = "synthetic.secret-value"
_ID = "3f2b8c1e-5d4a-4b7e-9c2f-1a6d8e0b4c71"
_OTHER_ID = "a9e04d6b-2c3f-4e18-8b5a-7d1c9f3e2a60"
_VERSION: dict[str, int | None] = {"major": 3, "minor": 2, "patch": 0, "prerelease": None}
_PATHS = ("/api/server/ping", "/api/server/version", "/api/api-keys/me", "/api/users/me")

type Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def sandbox_thread_wakeup(monkeypatch: pytest.MonkeyPatch) -> None:
    left, right = socket.socketpair()
    with left, right:
        try:
            left.send(b"x")
        except PermissionError:
            # Execute the real SQLite transaction on the test loop when cross-thread
            # wakeups are unavailable. CI exercises the production thread handoff.
            async def inline[T](function: Callable[..., T], *args: object) -> T:
                return function(*args)

            monkeypatch.setattr(asyncio, "to_thread", inline)


def _settings(path: Path, **values: object) -> Settings:
    return load_settings(
        **{
            "data_dir": path,
            "immich_url": "https://immich.example.invalid",
            "immich_api_key": _KEY,
            **values,
        }
    )


def _fixture(
    request: httpx.Request,
    *,
    version: dict[str, int | None] = _VERSION,
    permissions: frozenset[str] = REQUIRED_PERMISSIONS,
    user_id: str = _ID,
    admin: bool = False,
) -> httpx.Response:
    path = request.url.path
    if path in _PATHS[:2]:
        assert "x-api-key" not in request.headers
    else:
        assert request.headers["x-api-key"] == _KEY
    payload = {
        _PATHS[0]: {"res": "pong"},
        _PATHS[1]: version,
        _PATHS[2]: {"permissions": sorted(permissions)},
        _PATHS[3]: {"id": user_id, "isAdmin": admin},
    }[path]
    return httpx.Response(200, json=payload)


def _check(settings: Settings, handler: Handler) -> ConnectionReport:
    async def run() -> ConnectionReport:
        async with ImmichClient(settings, transport=httpx.MockTransport(handler)) as client:
            return await check_connection(settings, client)

    return asyncio.run(run())


@pytest.mark.parametrize(
    ("values", "accepted"),
    [
        ({"minor": 1, "patch": 9}, False),
        ({}, True),
        ({"prerelease": 1}, False),
        ({"minor": 4, "patch": 2}, True),
        ({"minor": 4, "patch": 2, "featureLevel": 1}, True),
    ],
)
def test_version_and_order(tmp_path: Path, values: dict[str, int], accepted: bool) -> None:
    initialize_database(tmp_path)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return _fixture(request, version={**_VERSION, **values})

    report = _check(_settings(tmp_path), handler)
    if accepted:
        assert report.status is Status.OK
        assert report.findings[0].code == "connection_ok"
        assert calls == list(_PATHS)
    else:
        assert report.status is Status.ERROR
        assert report.findings[0].code == "unsupported_version"
        found = "3.2.0-prerelease.1" if "prerelease" in values else "3.1.9"
        assert f"from {found} to 3.2.0" in report.findings[0].message
        assert calls == list(_PATHS[:2])


@pytest.mark.parametrize(
    ("values", "names"),
    [
        ({"immich_url": None}, "IMMICH_MEMORIES_IMMICH_URL"),
        ({"immich_api_key": None}, "IMMICH_MEMORIES_IMMICH_API_KEY"),
        (
            {"immich_url": None, "immich_api_key": None},
            "IMMICH_MEMORIES_IMMICH_URL, IMMICH_MEMORIES_IMMICH_API_KEY",
        ),
    ],
)
def test_missing_configuration(tmp_path: Path, values: dict[str, object], names: str) -> None:
    report = asyncio.run(check_connection(_settings(tmp_path, **values)))
    assert report == ConnectionReport.error("missing_configuration", f"Set {names}.")


@pytest.mark.parametrize("code", ["timeout", "connection_failed", "tls_failed", "redirect"])
def test_ping_failure_stops_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    async def no_delay(seconds: float) -> None:
        pass

    monkeypatch.setattr(asyncio, "sleep", no_delay)

    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.url.path == _PATHS[0]
        assert "x-api-key" not in request.headers
        if code == "timeout":
            raise httpx.ReadTimeout(_KEY, request=request)
        if code == "connection_failed":
            raise httpx.ConnectError(_KEY, request=request)
        if code == "tls_failed":
            try:
                raise ssl.SSLCertVerificationError(_KEY)
            except ssl.SSLError as exc:
                raise httpx.ConnectError(_KEY, request=request) from exc
        return httpx.Response(302, headers={"Location": "https://elsewhere.example.invalid"})

    report = _check(_settings(tmp_path), handler)
    assert report.status is Status.ERROR
    assert report.findings[0].code == code
    assert _KEY not in repr(report)
    if code == "tls_failed":
        assert attempts == 1
        assert "IMMICH_MEMORIES_IMMICH_CA_BUNDLE" in report.findings[0].message
    if code == "redirect":
        assert "path prefix" in report.findings[0].message


def test_unreadable_ca_bundle(tmp_path: Path) -> None:
    report = asyncio.run(check_connection(_settings(tmp_path, immich_ca_bundle=tmp_path / _KEY)))
    assert report.findings[0].code == "tls_failed"
    assert _KEY not in repr(report)


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        (_PATHS[2], 401, "key_rejected"),
        (_PATHS[2], 403, "key_rejected"),
        (_PATHS[3], 403, "access_denied"),
        (_PATHS[0], 404, "request_failed"),
        (_PATHS[1], 200, "invalid_response"),
    ],
)
def test_api_errors_are_sanitized(tmp_path: Path, path: str, status: int, code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == path:
            return httpx.Response(status, json={"error": _KEY})
        return _fixture(request)

    report = _check(_settings(tmp_path), handler)
    assert report.status is Status.ERROR
    assert report.findings[0].code == code
    assert _KEY not in repr(report)
    if code == "key_rejected":
        assert "IMMICH_MEMORIES_IMMICH_API_KEY_FILE" in report.findings[0].message


def test_invalid_api_key_configuration(tmp_path: Path) -> None:
    report = _check(_settings(tmp_path, immich_api_key="synthetic-æ"), _fixture)
    assert report.findings[0].code == "invalid_configuration"


def test_missing_permissions_are_listed_and_stop_identity(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path != _PATHS[3]
        return _fixture(request, permissions=REQUIRED_PERMISSIONS - {"person.read", "asset.view"})

    report = _check(_settings(tmp_path), handler)
    assert report.status is Status.ERROR
    assert report.findings[0].code == "missing_permissions"
    assert "asset.view, person.read" in report.findings[0].message


@pytest.mark.parametrize("scheme", ["http", "HTTP", "Http"])
def test_all_and_extra_permissions_admin_and_http_warnings(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, scheme: str
) -> None:
    initialize_database(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return _fixture(request, permissions=frozenset({"all", "asset.delete", _KEY}), admin=True)

    report = _check(_settings(tmp_path, immich_url=f"{scheme}://immich.example.invalid"), handler)
    log_report(report)
    assert report.status is Status.WARNING
    assert [f.code for f in report.findings] == [
        "all_permission",
        "extra_permissions",
        "admin_account",
        "plain_http",
    ]
    assert "asset.delete" in report.findings[1].message
    assert _KEY not in repr(report)
    assert _KEY not in caplog.text
    assert caplog.messages == [
        f"Immich connection check code={f.code} severity=warning" for f in report.findings
    ]


def test_identity_insert_update_and_refusal(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    settings = _settings(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        for user, minor, expected_status, stored_minor in (
            (_ID, 2, Status.OK, 2),
            (_ID, 3, Status.OK, 3),
            (_OTHER_ID, 4, Status.ERROR, 3),
        ):
            handler = partial(_fixture, user_id=user, version={**_VERSION, "minor": minor})
            report = _check(settings, handler)
            assert report.status is expected_status
            if expected_status is Status.ERROR:
                assert report.findings[0].code == "identity_changed"
            with engine.connect() as connection:
                row = connection.execute(sa.select(instance)).mappings().one()
                assert row["immich_user_id"] == UUID(_ID)
                assert row["last_seen_version"] == f"3.{stored_minor}.0"
    finally:
        engine.dispose()


def test_identity_storage_error(tmp_path: Path) -> None:
    report = _check(_settings(tmp_path), _fixture)
    assert report.findings[0].code == "identity_storage_failed"


def test_lifespan_runs_connection_check_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        reached_ping = asyncio.Event()
        respond = asyncio.Event()
        checks = 0

        async def ping(request: httpx.Request) -> httpx.Response:
            assert request.url.path == _PATHS[0]
            reached_ping.set()
            await respond.wait()
            raise httpx.ConnectError(_KEY, request=request)

        original_check = check_connection

        async def injected(settings: Settings, client: ImmichClient | None) -> ConnectionReport:
            nonlocal checks
            checks += 1
            assert client is not None
            return await original_check(settings, client)

        original_sleep = asyncio.sleep

        async def no_retry_delay(seconds: float) -> None:
            # Shorten only client retry delays, preserving the session sweeper.
            if seconds > 15:
                await original_sleep(seconds)

        monkeypatch.setattr(asyncio, "sleep", no_retry_delay)
        monkeypatch.setattr("app.main.check_connection", injected)
        monkeypatch.setattr(
            "app.main.ImmichClient",
            lambda settings: ImmichClient(settings, transport=httpx.MockTransport(ping)),
        )
        app = create_app(_settings(tmp_path))
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            await reached_ping.wait()
            assert app.state.connection_report is None
            respond.set()
            # Yield to the connection task without using the patched retry sleep.
            while app.state.connection_report is None:
                loop = asyncio.get_running_loop()
                tick = loop.create_future()
                loop.call_soon(tick.set_result, None)
                await tick
            assert app.state.connection_report.findings[0].code == "connection_failed"
            assert checks == 1

    asyncio.run(run())
    assert _KEY not in caplog.text
    assert "code=connection_failed severity=error" in caplog.text


@pytest.mark.parametrize(("status", "exit_code"), list(zip(Status, (0, 1, 2), strict=True)))
def test_cli_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: Status,
    exit_code: int,
) -> None:
    async def fake(settings: Settings) -> ConnectionReport:
        assert settings.immich_configured
        return ConnectionReport((Finding("fixture", status, "Synthetic finding."),))

    monkeypatch.setattr(cli, "load_settings", lambda: _settings(tmp_path))
    monkeypatch.setattr(cli, "check_connection", fake)
    assert cli.main() == exit_code
    captured = capsys.readouterr()
    assert f"Immich connection: {status}" in captured.out
    assert _KEY not in captured.out + captured.err


def test_ok_log_contains_only_code_and_severity(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    log_report(ConnectionReport((Finding("connection_ok", Status.OK, "Synthetic finding."),)))
    assert caplog.messages == ["Immich connection check code=connection_ok severity=ok"]


def test_lifespan_records_unexpected_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        attempted = asyncio.Event()

        async def fail(settings: Settings, client: ImmichClient | None) -> ConnectionReport:
            attempted.set()
            raise RuntimeError(_KEY)

        monkeypatch.setattr("app.main.check_connection", fail)
        app = create_app(_settings(tmp_path))
        caplog.clear()
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            await attempted.wait()
            assert app.state.connection_report.status is Status.ERROR
            assert app.state.connection_report.findings[0].code == "check_failed"
            assert _KEY not in repr(app.state.connection_report)

    asyncio.run(run())
    assert caplog.messages == [
        "Immich connection check code=check_failed severity=error exception=RuntimeError"
    ]
    assert _KEY not in caplog.text
    assert caplog.records[0].exc_info is None
