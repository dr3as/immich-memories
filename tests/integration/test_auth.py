import asyncio
import json
import re
import socket
from base64 import b64decode
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Barrier
from time import perf_counter
from uuid import UUID, uuid4
from zipfile import ZIP_STORED, ZipFile

import anyio.to_thread
import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy.engine import Engine
from starlette.routing import BaseRoute, Mount

from app import reset_admin
from app.config import ConfigError, Settings, load_settings
from app.core.admin import Result, UserManagement
from app.core.auth import Auth, LoginThrottle, hash_password, password_policy
from app.core.exports_web import FAILURE_TEXT
from app.database import create_database_engine, initialize_database
from app.database.schema import (
    exclusions,
    export_asset_failures,
    export_jobs,
    export_profiles,
    instance,
    review_items,
    review_runs,
    selected_people,
    sessions,
    settings,
    users,
)
from app.main import create_app
from app.services.connection import ConnectionReport
from app.services.discovery import DiscoveryQuery, DiscoveryResult
from app.services.exports import ExportInfo, ExportManager
from app.services.identity import require_immich_identity
from app.services.immich import _CONCURRENCY, ImmichClient, ImmichError, ImmichUnavailableError
from app.services.review import MAX_SAVED_SEARCHES, list_runs, rename_run, store_run

_INITIAL = "admin"
_CHANGED = "a much longer synthetic passphrase"
_NEXT = "a different synthetic passphrase"
_COOKIE = "immich_session"


@pytest.fixture(autouse=True)
def sandbox_thread_wakeup(monkeypatch: pytest.MonkeyPatch) -> None:
    left, right = socket.socketpair()
    with left, right:
        try:
            left.send(b"x")
        except PermissionError:
            # Integration assertions use the actual Argon2 operation inline in
            # sandboxes which cannot wake the event loop from a worker.
            async def inline[**P, T](
                function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
            ) -> T:
                return function(*args, **kwargs)

            monkeypatch.setattr(asyncio, "to_thread", inline)

            async def inline_anyio[T](
                function: Callable[..., T], *args: object, **options: object
            ) -> T:
                return function(*args)

            monkeypatch.setattr(anyio.to_thread, "run_sync", inline_anyio)


def _app(path: Path, **values: object) -> FastAPI:
    return create_app(load_settings(data_dir=path, **values))


def _client(app: FastAPI, base_url: str = "http://127.0.0.1:8080") -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base_url, follow_redirects=False
    )


@asynccontextmanager
async def _running(
    app: FastAPI, base_url: str = "http://127.0.0.1:8080"
) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app), _client(app, base_url) as client:
        yield client


def _csrf(page: httpx.Response) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match is not None
    return match[1]


async def _login(
    client: httpx.AsyncClient, username: str = _INITIAL, supplied: str = _INITIAL
) -> httpx.Response:
    page = await client.get("/login")
    csrf = _csrf(page)
    return await client.post(
        "/login",
        data={"username": username, "password": supplied, "csrf_token": csrf},
        headers=_browser(page),
    )


async def _change(
    client: httpx.AsyncClient, current: str, new: str, username: str = _INITIAL
) -> httpx.Response:
    page = await client.get("/account/password")
    csrf = _csrf(page)
    return await client.post(
        "/account/password",
        data={
            "username": username,
            "current_password": current,
            "new_password": new,
            "confirm_password": new,
        },
        headers={**_browser(page), "X-CSRF-Token": csrf},
    )


def test_bootstrap_once(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    first = _app(tmp_path)
    second = _app(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.connect() as db:
            user = db.execute(sa.select(users)).mappings().one()
            assert user["username"] == _INITIAL
            assert user["role"] == "admin"
            assert user["must_change_password"] is True
            assert user["password_hash"].startswith("$argon2id$")
            assert db.scalar(sa.select(settings.c.user_id)) == user["id"]
            assert user["password_hash"] not in caplog.text
        assert sum("Default administrator password" in m for m in caplog.messages) == 2
    finally:
        engine.dispose()
    assert first is not second


def test_login_failures_match_and_unknown_user_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app.core import auth

    app = _app(tmp_path)
    verified: list[str] = []
    original = auth._verify

    def spy(encoded: str, raw: str) -> bool:
        verified.append(encoded)
        return original(encoded, raw)

    monkeypatch.setattr(auth, "_verify", spy)

    async def run() -> None:
        async with _running(app) as client:
            wrong = await _login(client, supplied=_CHANGED)
            unknown = await _login(client, "unknown", _CHANGED)
            assert wrong.status_code == unknown.status_code == 401
            assert wrong.text.replace(_csrf(wrong), "") == unknown.text.replace(_csrf(unknown), "")
            assert _CHANGED not in caplog.text + wrong.text + unknown.text
            assert len(verified) == 2 and verified[0] != verified[1]
            assert all(value.startswith("$argon2id$") for value in verified)
            assert all(value not in caplog.text + wrong.text + unknown.text for value in verified)

    asyncio.run(run())


def test_session_rotation_revocation_and_account_rename(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as first, _client(app) as second:
            assert (await _login(first)).headers["location"] == "/account/password"
            old = first.cookies[_COOKIE]
            assert (await _login(first)).status_code == 303
            intermediate = first.cookies[_COOKIE]
            assert old != intermediate
            assert (await _login(second)).status_code == 303
            other = second.cookies[_COOKIE]
            response = await _change(first, _INITIAL, _CHANGED, "Fixture")
            assert response.status_code == 303
            assert first.cookies[_COOKIE] not in {old, intermediate, other}
            assert (await first.get("/")).status_code == 200
            assert (await second.get("/account/password")).status_code == 401
            assert (await _login(second, "fIXTURE", _CHANGED)).headers["location"] == "/"
            assert (await _change(first, _CHANGED, _NEXT)).status_code == 303
            assert (await second.get("/")).status_code == 401
            assert all(value not in caplog.text for value in (old, intermediate, other, _CHANGED))
            engine = create_database_engine(tmp_path)
            try:
                with engine.connect() as db:
                    stored = db.scalars(sa.select(sessions.c.id)).all()
                    assert stored == [sha256(first.cookies[_COOKIE].encode()).hexdigest()]
            finally:
                engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("expiry", ["idle", "absolute"])
def test_expired_sessions_are_deleted(tmp_path: Path, expiry: str) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            assert (await _login(client)).status_code == 303
            engine = create_database_engine(tmp_path)
            try:
                now = datetime.now(UTC)
                values = (
                    {"last_seen_at": now - timedelta(hours=3)}
                    if expiry == "idle"
                    else {"absolute_expires_at": now - timedelta(seconds=1)}
                )
                with engine.begin() as db:
                    db.execute(sessions.update().values(values))
                assert (await client.get("/account/password")).status_code == 401
                with engine.connect() as db:
                    assert db.scalar(sa.select(sa.func.count()).select_from(sessions)) == 0
            finally:
                engine.dispose()

    asyncio.run(run())


_PUBLIC = {("GET", "/healthz"), ("GET", "/login"), ("POST", "/login")}
_RESTRICTED = {("GET", "/account/password"), ("POST", "/account/password"), ("POST", "/logout")}
_PEOPLE = {("GET", "/people"), ("POST", "/people"), ("GET", "/people/{person_id}/thumbnail")}
_REVIEW = {
    ("POST", "/exports"),
    ("GET", "/exports/{job_id}"),
    ("GET", "/exports/{job_id}/download"),
    ("GET", "/exports"),
    ("GET", "/exports/{job_id}/delete"),
    ("POST", "/exports/{job_id}/delete"),
    ("POST", "/exports/{job_id}/cancel"),
    ("GET", "/profiles"),
    ("POST", "/profiles"),
    ("POST", "/profiles/{profile_id}"),
    ("POST", "/profiles/{profile_id}/delete"),
    ("GET", "/settings"),
    ("POST", "/settings"),
    ("GET", "/exclusions"),
    ("POST", "/exclusions/{asset_id}/restore"),
    ("POST", "/review/items/{asset_id}/exclude"),
    ("GET", "/search"),
    ("POST", "/search"),
    ("GET", "/review"),
    ("GET", "/searches"),
    ("POST", "/searches/{run_id}/rename"),
    ("POST", "/searches/{run_id}/refresh"),
    ("GET", "/searches/{run_id}/delete"),
    ("POST", "/searches/{run_id}/delete"),
    ("POST", "/review/selection"),
    ("GET", "/review/items/{asset_id}"),
    ("POST", "/review/items/{asset_id}"),
    ("GET", "/review/items/{asset_id}/thumbnail"),
}
_PRIVATE = {("GET", "/")} | _RESTRICTED | _PEOPLE | _REVIEW
_ORIGIN = "http://127.0.0.1:8080"
_ADMIN = {
    ("GET", "/admin"),
    ("POST", "/admin/users"),
    ("POST", "/admin/users/{user_id}/role"),
    ("POST", "/admin/users/{user_id}/password"),
    ("GET", "/admin/users/{user_id}/delete"),
    ("POST", "/admin/users/{user_id}/delete"),
}


def _browser(page: httpx.Response) -> dict[str, str]:
    return {
        "Origin": str(page.url.copy_with(path="", query=None)).rstrip("/"),
        "Referer": str(page.url),
        "Sec-Fetch-Site": "same-origin",
    }


def test_route_inventory_and_deny_by_default(tmp_path: Path) -> None:
    app = _app(tmp_path)

    def inventory(routes: list[BaseRoute]) -> tuple[set[tuple[str, str]], list[str]]:
        endpoints: set[tuple[str, str]] = set()
        mounts: list[str] = []
        for route in routes:
            if isinstance(route, APIRoute):
                endpoints.update((method, route.path) for method in route.methods or ())
            elif isinstance(route, Mount):
                mounts.append(route.path)
            else:
                # Recent FastAPI versions keep included routers nested.
                router = getattr(route, "original_router", None)
                assert router is not None, type(route)
                nested, nested_mounts = inventory(router.routes)
                endpoints.update(nested)
                mounts.extend(nested_mounts)
        return endpoints, mounts

    endpoints, mounts = inventory(app.routes)
    assert endpoints == _PUBLIC | _PRIVATE | _ADMIN
    assert mounts == ["/static"]

    private_paths = {
        (
            method,
            path.replace("{person_id}", str(UUID(int=1)))
            .replace("{asset_id}", str(UUID(int=1)))
            .replace("{profile_id}", "1")
            .replace("{job_id}", str(UUID(int=1)))
            .replace("{run_id}", str(UUID(int=1))),
        )
        for method, path in _PRIVATE
    }
    admin_paths = {(method, path.replace("{user_id}", "1")) for method, path in _ADMIN}

    # A test-only route exercises the default policy for a later admin router.
    @app.get("/admin/probe")
    async def admin_probe() -> dict[str, bool]:
        return {"allowed": True}

    async def run() -> None:
        async with _running(app) as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/static/auth.css")).status_code == 200
            for method, path in private_paths | admin_paths | {("GET", "/admin/probe")}:
                assert (await client.request(method, path)).status_code == 401
            assert (await _login(client)).status_code == 303
            for method, path in (
                (private_paths - _RESTRICTED) | admin_paths | {("GET", "/admin/probe")}
            ):
                assert (await client.request(method, path)).status_code == 403
            redirected = await client.get("/", headers={"Accept": "text/html"})
            assert redirected.status_code == 303
            assert redirected.headers["Location"] == "/account/password"
            assert (await client.get("/account/password")).status_code == 200
            assert (await _change(client, _INITIAL, _CHANGED)).status_code == 303
            assert (await client.get("/admin/probe")).status_code == 200
            engine = create_database_engine(tmp_path)
            try:
                with engine.begin() as db:
                    db.execute(users.update().values(role="user"))
                for method, path in admin_paths | {("GET", "/admin/probe")}:
                    assert (await client.request(method, path)).status_code == 403
            finally:
                engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("path", ["/login", "/account/password", "/logout"])
def test_csrf_validation_for_all_mutating_routes(tmp_path: Path, path: str) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            if path != "/login":
                assert (await _login(client)).status_code == 303
            page = await client.get("/login" if path == "/login" else "/account/password")
            csrf = _csrf(page)
            for headers, supplied in (
                ({"Origin": _ORIGIN}, ""),
                ({"Origin": _ORIGIN}, "invalid"),
                ({"Origin": "https://example.invalid"}, csrf),
                ({"Origin": _ORIGIN, "Sec-Fetch-Site": "cross-site"}, csrf),
                ({}, csrf),
            ):
                response = await client.post(path, headers=headers, data={"csrf_token": supplied})
                assert response.status_code == 403
                assert not response.content
                assert csrf not in response.text
            if path == "/logout":
                logout = await client.post(
                    path,
                    headers={"Referer": _ORIGIN + "/account/password"},
                    data={"csrf_token": csrf},
                )
                assert logout.status_code == 303
                assert (await client.get("/account/password")).status_code == 401

    asyncio.run(run())


def test_review_and_export_posts_require_csrf(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            assert (await _login(client)).status_code == 303
            assert (await _change(client, _INITIAL, _CHANGED)).status_code == 303
            page = await client.get("/account/password")
            headers = _browser(page)
            for method, template in sorted(_REVIEW):
                if method != "POST":
                    continue
                path = (
                    template.replace("{asset_id}", str(UUID(int=1)))
                    .replace("{job_id}", str(UUID(int=2)))
                    .replace("{run_id}", str(UUID(int=3)))
                    .replace("{profile_id}", "1")
                )
                for data in ({}, {"csrf_token": "incorrect"}):
                    response = await client.post(path, headers=headers, data=data)
                    assert response.status_code == 403, path
                    assert not response.content

    asyncio.run(run())


@pytest.mark.parametrize(
    ("base", "proxy", "secure"),
    [("http", "", False), ("https", "", True), ("http", "127.0.0.1", True)],
)
def test_cookie_flags_and_trusted_proxy(
    tmp_path: Path, base: str, proxy: str, secure: bool
) -> None:
    app = _app(tmp_path, trusted_proxies=proxy)

    async def run() -> None:
        async with _running(app, f"{base}://127.0.0.1:8080") as client:
            forwarded = {"X-Forwarded-Proto": "https"}
            login = await client.get("/login", headers=forwarded)
            pre_cookie = login.headers["set-cookie"]
            assert ("__Host-immich_login=" in pre_cookie) == secure
            assert ("; Secure" in pre_cookie) == secure
            if proxy:
                secure_cookie = re.search(r"__Host-immich_login=([^;]+)", pre_cookie)
                assert secure_cookie is not None
                forwarded["Cookie"] = "__Host-immich_login=" + secure_cookie[1]
            origin = ("https" if secure else "http") + "://127.0.0.1:8080"
            response = await client.post(
                "/login",
                headers={**forwarded, "Origin": origin},
                data={"username": _INITIAL, "password": _INITIAL, "csrf_token": _csrf(login)},
            )
            assert response.status_code == 303
            cookie = next(
                value for value in response.headers.get_list("set-cookie") if _COOKIE in value
            )
            assert ("__Host-immich_session=" in cookie) == secure
            assert ("; Secure" in cookie) == secure
            assert all(flag in cookie for flag in ("HttpOnly", "Path=/", "SameSite=strict"))
            assert "Domain=" not in cookie

    asyncio.run(run())


def test_rate_limits_and_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = 100.0
    monkeypatch.setattr("app.core.auth.monotonic", lambda: clock)
    limit = LoginThrottle()
    old_window = limit.allow("127.0.0.1", "fixture")
    assert old_window is not None
    for _ in range(limit.per_pair - 1):
        assert limit.allow("127.0.0.1", "fixture") is not None
    assert limit.allow("127.0.0.1", "fixture") is None
    for _ in range(limit.global_limit - limit.per_pair):
        window = limit.allow("127.0.0.1", "successful")
        assert window is not None
        limit.verified("127.0.0.1", "successful", window)
    assert limit.allow("127.0.0.2", "other") is None
    clock += limit.window_seconds
    for _ in range(limit.per_pair):
        assert limit.allow("127.0.0.1", "fixture") is not None
    limit.verified("127.0.0.1", "fixture", old_window)
    assert limit.allow("127.0.0.1", "fixture") is None


def test_successful_login_and_account_verification_clear_pair(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            assert (await _login(client)).status_code == 303
            for _ in range(LoginThrottle.per_pair - 1):
                assert (await _change(client, _NEXT, _CHANGED)).status_code == 403
            assert (await _change(client, _INITIAL, _CHANGED)).status_code == 303
            for _ in range(LoginThrottle.per_pair + 1):
                assert (await _login(client, supplied=_CHANGED)).status_code == 303
            for _ in range(LoginThrottle.per_pair):
                assert (await _login(client, supplied=_NEXT)).status_code == 401
            assert (await _login(client, supplied=_CHANGED)).status_code == 429

    asyncio.run(run())


@pytest.mark.parametrize(
    ("peer", "forwarded", "visible"),
    [
        ("127.0.0.1", None, True),
        ("::1", None, True),
        ("192.0.2.1", None, False),
        ("192.0.2.1", "127.0.0.1", False),
        ("192.0.2.2", "::1", True),
        ("192.0.2.2", "192.0.2.1", False),
    ],
)
def test_login_banner_uses_effective_loopback_address(
    tmp_path: Path, peer: str, forwarded: str | None, visible: bool
) -> None:
    app = _app(tmp_path, trusted_proxies="192.0.2.2")

    async def run() -> None:
        transport = httpx.ASGITransport(app=app, client=(peer, 50000))
        headers = {"X-Forwarded-For": forwarded} if forwarded else {}
        async with httpx.AsyncClient(transport=transport, base_url=_ORIGIN) as client:
            page = await client.get("/login", headers=headers)
            assert ('role="status"' in page.text) is visible
            assert 'action="/logout"' not in page.text
            failed = await client.post(
                "/login",
                headers={**headers, **_browser(page)},
                data={"csrf_token": _csrf(page), "username": "admin", "password": _NEXT},
            )
            assert failed.status_code == 401
            assert ('role="status"' in failed.text) is visible

    asyncio.run(run())


def test_admin_can_sign_out_from_shared_layout(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            await _login(client)
            await _change(client, _INITIAL, _CHANGED)
            for path in ("/", "/account/password", "/admin", "/admin/users/1/delete"):
                page = await client.get(path)
                assert page.text.count('action="/logout"') == 1
            logout_form = page.text.split('action="/logout"', 1)[1].split("</form>", 1)[0]
            match = re.search(r'name="csrf_token" value="([^"]+)"', logout_form)
            assert match is not None
            result = await client.post(
                "/logout", headers=_browser(page), data={"csrf_token": match[1]}
            )
            assert result.status_code == 303 and result.headers["location"] == "/login"
            assert (await client.get("/admin")).status_code == 401

    asyncio.run(run())


def test_password_policy_and_username_conflict(tmp_path: Path) -> None:
    assert not password_policy(_INITIAL, "other", _NEXT)
    assert not password_policy("x" * 1025, "other", _NEXT)
    assert not password_policy(_CHANGED, "other", _CHANGED)
    assert not password_policy("\uff26ixture username", "fixture username", _NEXT)
    assert password_policy(_CHANGED, "other", _NEXT)
    app = _app(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                users.insert().values(
                    username="Fixture", username_key="fixture", password_hash=_NEXT, role="user"
                )
            )
    finally:
        engine.dispose()

    async def run() -> None:
        async with _running(app) as client:
            assert (await _login(client)).status_code == 303
            assert (await _change(client, _INITIAL, _CHANGED, "FIXTURE")).status_code == 409
            assert (await client.get("/")).status_code == 403

    asyncio.run(run())


@pytest.mark.parametrize("proxy", ["*", "reverse-proxy", "127.0.0.1,"])
def test_trusted_proxy_validation(proxy: str) -> None:
    with pytest.raises(ConfigError, match="IMMICH_MEMORIES_TRUSTED_PROXIES"):
        load_settings(trusted_proxies=proxy)


def test_timeout_validation() -> None:
    with pytest.raises(ConfigError, match="IMMICH_MEMORIES_SESSION_IDLE_SECONDS"):
        load_settings(session_idle_seconds=121, session_absolute_seconds=120)


def test_browser_form_flow_uses_same_origin_referrers(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:

            async def post(path: str, page: httpx.Response, **fields: str) -> httpx.Response:
                assert page.headers["Referrer-Policy"] == "same-origin"
                return await client.post(
                    path,
                    data={"csrf_token": _csrf(page), **fields},
                    headers={
                        "Origin": _ORIGIN,
                        "Referer": str(page.url),
                        "Sec-Fetch-Site": "same-origin",
                        "Sec-Fetch-Mode": "navigate",
                        "Sec-Fetch-Dest": "document",
                    },
                )

            login = await client.get("/login")
            rejected = await client.post(
                "/login",
                data={"csrf_token": _csrf(login), "username": _INITIAL, "password": _INITIAL},
                headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"},
            )
            assert rejected.status_code == 403
            assert not rejected.content
            signed_in = await post("/login", login, username=_INITIAL, password=_INITIAL)
            assert signed_in.headers["Location"] == "/account/password"
            changed = await post(
                "/account/password",
                await client.get("/account/password"),
                username=_INITIAL,
                current_password=_INITIAL,
                new_password=_CHANGED,
                confirm_password=_CHANGED,
            )
            assert changed.headers["Location"] == "/"
            home = await client.get("/")
            assert home.status_code == 200
            signed_out = await post("/logout", home)
            assert signed_out.headers["Location"] == "/login"
            assert (await client.get("/")).status_code == 401

    asyncio.run(run())


def test_session_activity_refresh_is_throttled(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            assert (await _login(client)).status_code == 303
            engine = create_database_engine(tmp_path)
            try:

                def last_seen() -> datetime:
                    with engine.connect() as db:
                        value = db.scalar(sa.select(sessions.c.last_seen_at))
                        assert isinstance(value, datetime)
                        return value

                first = last_seen()
                assert (await client.get("/account/password")).status_code == 200
                assert last_seen() == first
                old = datetime.now(UTC) - timedelta(seconds=65)
                with engine.begin() as db:
                    db.execute(sessions.update().values(last_seen_at=old))
                assert (await client.get("/account/password")).status_code == 200
                assert last_seen() > old
            finally:
                engine.dispose()

    asyncio.run(run())


def test_https_origin_proxy_warning_is_once_and_sanitized(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            page = await client.get("/login")
            for _ in range(2):
                response = await client.post(
                    "/login",
                    data={"csrf_token": _csrf(page), "username": _INITIAL, "password": _INITIAL},
                    headers={
                        "Origin": "https://private.example.invalid",
                        "Sec-Fetch-Site": "same-origin",
                    },
                )
                assert response.status_code == 403
                assert not response.content

    asyncio.run(run())
    assert (
        caplog.messages.count(
            "HTTPS Origin received over HTTP. Check IMMICH_MEMORIES_TRUSTED_PROXIES."
        )
        == 1
    )
    assert "private.example.invalid" not in caplog.text


async def _admin_post(
    client: httpx.AsyncClient, page: httpx.Response, path: str, **fields: str
) -> httpx.Response:
    assert page.headers["Referrer-Policy"] == "same-origin"
    headers = _browser(page)
    csrf = _csrf(page)
    for bad_headers, bad_fields in (
        (headers, fields),
        (headers, {**fields, "csrf_token": "incorrect"}),
        ({**headers, "Origin": "https://other.invalid"}, {**fields, "csrf_token": csrf}),
    ):
        refused = await client.post(path, data=bad_fields, headers=bad_headers)
        assert refused.status_code == 403
    return await client.post(path, data={**fields, "csrf_token": csrf}, headers=headers)


def test_admin_browser_flows(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    app = _app(tmp_path)
    engine = create_database_engine(tmp_path)

    async def run() -> None:
        async with _running(app) as admin, _client(app) as second:
            assert (
                "An administrator still uses the default password"
                in (await admin.get("/login")).text
            )
            assert (await _login(admin)).headers["location"] == "/account/password"
            assert (await _change(admin, _INITIAL, _CHANGED)).status_code == 303
            page = await admin.get("/admin")
            assert "An administrator still uses the default password" not in page.text
            assert (
                "An administrator still uses the default password"
                not in (await second.get("/login")).text
            )
            mismatch = await _admin_post(
                admin, page, "/admin/users", username="Member", role="user", password=_NEXT
            )
            assert mismatch.status_code == 400
            assert "The new passwords do not match." in mismatch.text
            created = await _admin_post(
                admin,
                page,
                "/admin/users",
                username="Member",
                role="user",
                password=_NEXT,
                confirm_password=_NEXT,
            )
            assert created.status_code == 303
            assert _NEXT not in created.text
            with engine.connect() as db:
                account = db.execute(users.select().where(users.c.username == "Member")).one()
                user_id, encoded = account.id, account.password_hash
                assert db.scalar(settings.select().where(settings.c.user_id == user_id)) == user_id
            path = f"/admin/users/{user_id}"
            page = await admin.get("/admin")
            assert "Member" in page.text
            assert (await _login(second, "member", _NEXT)).headers[
                "location"
            ] == "/account/password"
            assert (await second.get("/admin")).status_code == 403
            assert (await _change(second, _NEXT, _CHANGED, "Member")).status_code == 303
            assert (await second.get("/admin")).status_code == 403
            old_session = second.cookies[_COOKIE]
            assert (await _admin_post(admin, page, path + "/role", role="admin")).status_code == 303
            assert (await second.get("/admin")).status_code == 200
            mismatch = await _admin_post(admin, page, path + "/password", password=_NEXT)
            assert mismatch.status_code == 400
            assert "The new passwords do not match." in mismatch.text
            reset = await _admin_post(
                admin, page, path + "/password", password=_NEXT, confirm_password=_NEXT
            )
            assert reset.status_code == 303
            assert (await second.get("/")).status_code == 401
            assert (await _login(second, "Member", _NEXT)).headers[
                "location"
            ] == "/account/password"
            assert (await _change(second, _NEXT, _CHANGED, "Member")).status_code == 303
            with engine.begin() as db:
                db.execute(exclusions.insert().values(user_id=user_id, asset_id=uuid4()))
                db.execute(
                    export_profiles.insert().values(user_id=user_id, name="Test", jpeg_quality=90)
                )
                job_id = uuid4()
                db.execute(
                    export_jobs.insert().values(id=job_id, created_by=user_id, settings_snapshot={})
                )
            confirm = await admin.get(path + "/delete")
            assert confirm.status_code == 200 and "Member" in confirm.text
            without_confirmation = await _admin_post(
                admin, confirm, path + "/delete", confirmed="no"
            )
            assert without_confirmation.status_code == 400
            export_path = tmp_path / "exports" / f"{job_id}.zip"
            export_path.write_bytes(b"synthetic archive")
            (tmp_path / "exports" / f"{job_id}.part").write_bytes(b"synthetic partial")
            deleted = await _admin_post(admin, confirm, path + "/delete", confirmed="yes")
            assert deleted.status_code == 303
            assert not export_path.exists()
            assert not (tmp_path / "exports" / f"{job_id}.part").exists()
            with engine.connect() as db:
                assert (
                    db.scalar(sa.select(export_jobs.c.id).where(export_jobs.c.id == job_id)) is None
                )
            assert (await second.get("/")).status_code == 401
            with engine.connect() as db:
                for table in (settings, exclusions, export_profiles, sessions):
                    assert (
                        db.scalar(sa.select(table.c.user_id).where(table.c.user_id == user_id))
                        is None
                    )
            for secret in (_NEXT, _CHANGED, encoded, old_session):
                assert (
                    secret not in caplog.text + page.text + confirm.text + reset.text + deleted.text
                )
            assert _csrf(page) not in caplog.text + reset.text + deleted.text

    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_last_admin_and_self_delete(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        async with _running(app) as client:
            await _login(client)
            await _change(client, _INITIAL, _CHANGED)
            page = await client.get("/admin")
            demotion = await _admin_post(client, page, "/admin/users/1/role", role="user")
            assert demotion.status_code == 409
            confirm = await client.get("/admin/users/1/delete")
            deletion = await _admin_post(client, confirm, "/admin/users/1/delete", confirmed="yes")
            assert deletion.status_code == 409
            assert "last administrator" in demotion.text and "last administrator" in deletion.text
            added = await _admin_post(
                client,
                page,
                "/admin/users",
                username="Replacement",
                role="admin",
                password=_NEXT,
                confirm_password=_NEXT,
            )
            assert added.status_code == 303
            deletion = await _admin_post(client, confirm, "/admin/users/1/delete", confirmed="yes")
            assert deletion.status_code == 303 and deletion.headers["location"] == "/login"
            assert _COOKIE not in client.cookies
            assert (await client.get("/")).status_code == 401

    asyncio.run(run())


@pytest.mark.parametrize("operation", ["delete", "demote"])
def test_two_concurrent_admin_removals_leave_one(tmp_path: Path, operation: str) -> None:
    app = _app(tmp_path)
    engine = create_database_engine(tmp_path)
    auth = Auth(engine, load_settings(data_dir=tmp_path))
    management = UserManagement(auth)

    async def prepare() -> tuple[str, str]:
        async with _running(app) as first, _client(app) as second:
            await _login(first)
            await _change(first, _INITIAL, _CHANGED)
            response = await _admin_post(
                first,
                await first.get("/admin"),
                "/admin/users",
                username="Replacement",
                role="admin",
                password=_NEXT,
                confirm_password=_NEXT,
            )
            assert response.status_code == 303
            await _login(second, "Replacement", _NEXT)
            await _change(second, _NEXT, _CHANGED, "Replacement")
            return first.cookies[_COOKIE], second.cookies[_COOKIE]

    barrier = Barrier(2)

    def act(token: str) -> Result:
        actor = auth.session(token)
        assert actor is not None
        barrier.wait(timeout=10)
        if operation == "delete":
            return management.delete(actor, actor.account.id)
        return management.change_role(actor, actor.account.id, "user")

    try:
        tokens = asyncio.run(prepare())
        with ThreadPoolExecutor(2) as pool:
            assert set(pool.map(act, tokens)) == {Result.OK, Result.LAST_ADMIN}
        with engine.connect() as db:
            assert db.scalars(sa.select(users.c.id).where(users.c.role == "admin")).one()
    finally:
        engine.dispose()


def test_recovery_cli_and_startup_banner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("IMMICH_MEMORIES_DATA_DIR", str(tmp_path))
    app = _app(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                users.insert().values(
                    username="Member",
                    username_key="member",
                    role="user",
                    password_hash=hash_password(_NEXT),
                )
            )
        for name in ("missing", "Member"):
            assert reset_admin.main([name]) == 1
            assert capsys.readouterr().out == ""

        async def run() -> None:
            async with _running(app) as client:
                await _login(client)
                assert reset_admin.main(["ADMIN"]) == 0
                captured = capsys.readouterr()
                temporary = captured.out.strip()
                assert len(temporary) >= 32 and captured.out == temporary + "\n"
                assert temporary not in caplog.text + captured.err
                assert (await client.get("/account/password")).status_code == 401
                login_page = await client.get("/login")
                assert "An administrator still uses the default password" not in login_page.text
                assert temporary not in login_page.text
                assert (await _login(client, "admin", temporary)).headers[
                    "location"
                ] == "/account/password"

        asyncio.run(run())
    finally:
        engine.dispose()
    monkeypatch.setenv("IMMICH_MEMORIES_DATA_DIR", str(tmp_path / "missing"))
    assert reset_admin.main(["admin"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and str(tmp_path) not in captured.err


def test_banner_shown_to_signed_in_admin_until_default_account_renamed(tmp_path: Path) -> None:
    _app(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                users.insert().values(
                    username="Operator",
                    username_key="operator",
                    role="admin",
                    password_hash=hash_password(_CHANGED),
                )
            )
        app = _app(tmp_path)

        async def run() -> None:
            remote = httpx.ASGITransport(app=app, client=("192.0.2.1", 50000))
            async with (
                _running(app) as anonymous,
                httpx.AsyncClient(transport=remote, base_url=_ORIGIN) as operator,
            ):
                await _login(operator, "Operator", _CHANGED)
                assert 'role="status"' in (await operator.get("/admin")).text
                assert 'role="status"' in (await anonymous.get("/login")).text
                with engine.begin() as db:
                    db.execute(
                        users.update()
                        .where(users.c.id == 1)
                        .values(
                            username="Renamed",
                            username_key="renamed",
                        )
                    )
                assert 'role="status"' not in (await operator.get("/admin")).text
                assert 'role="status"' not in (await anonymous.get("/login")).text

        asyncio.run(run())
    finally:
        engine.dispose()


_PERSON_IDS = tuple(UUID(int=n, version=4) for n in range(1, 7))
_DIRECTORY_ACCOUNT = UUID(int=100, version=4)
_PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+C1ioAAAAASUVORK5CYII="
)


class _PeopleServer:
    account = _DIRECTORY_ACCOUNT
    clock = 0.0
    identity_status = 200
    list_status = 200
    active = 0
    peak = 0
    closed = False
    mime = "image/png"
    status = 200
    content = _PNG

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.list_pages: list[int] = []
        self.clients: list[ImmichClient] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            await asyncio.sleep(0.001)
            return self.respond(request)
        finally:
            self.active -= 1

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        if request.url.path == "/api/users/me":
            return httpx.Response(
                self.identity_status, json={"id": str(self.account), "isAdmin": False}
            )
        if request.url.path == "/api/people":
            if self.list_status != 200:
                return httpx.Response(self.list_status, content=b"Synthetic upstream body")
            assert request.url.params["withHidden"] == "false"
            page = int(request.url.params["page"])
            self.list_pages.append(page)
            pages = (
                [(0, "Person B", False), (1, "  ", False)],
                [(2, "person a", False), (3, "Person Hidden", True)],
                [(4, "Person <A>", False)],
            )
            return httpx.Response(
                200,
                json={
                    "people": [
                        {"id": str(_PERSON_IDS[index]), "name": name, "isHidden": hidden}
                        for index, name, hidden in pages[page - 1]
                    ],
                    "total": 5,
                    "hidden": 1,
                    "hasNextPage": page < len(pages),
                },
            )
        assert request.url.path == f"/api/people/{_PERSON_IDS[0]}/thumbnail"
        return httpx.Response(
            self.status, content=self.content, headers={"content-type": self.mime}
        )


def _people_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **values: object
) -> tuple[FastAPI, _PeopleServer]:
    server = _PeopleServer()

    class Transport(httpx.MockTransport):
        async def aclose(self) -> None:
            server.closed = True
            await super().aclose()

    def client(config: Settings) -> ImmichClient:
        instance = ImmichClient(config, transport=Transport(server.handle))
        server.clients.append(instance)
        return instance

    async def startup_check(settings: Settings, client: ImmichClient | None) -> ConnectionReport:
        assert client is server.clients[0]
        return ConnectionReport(())

    monkeypatch.setattr("app.main.ImmichClient", client)
    monkeypatch.setattr("app.main.check_connection", startup_check)
    monkeypatch.setattr("app.services.identity.monotonic", lambda: server.clock)
    app = _app(
        tmp_path,
        immich_url="https://immich.example.invalid",
        immich_api_key="synthetic-key",
        **values,
    )
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(instance.insert().values(id=1, immich_user_id=_DIRECTORY_ACCOUNT))
            db.execute(
                users.insert().values(
                    id=2,
                    username="Fixture",
                    username_key="fixture",
                    role="user",
                    password_hash=hash_password(_NEXT),
                )
            )
    finally:
        engine.dispose()
    return app, server


def test_people_preferences_are_private_and_stale_entries_prune_on_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _people_app(tmp_path, monkeypatch)
    engine = create_database_engine(tmp_path)
    stale = _PERSON_IDS[5]
    try:
        with engine.begin() as db:
            db.execute(selected_people.insert().values(user_id=1, person_id=stale, position=0))

        async def run() -> None:
            async with _running(app) as first, _client(app) as second:
                await _login(first)
                await _change(first, _INITIAL, _CHANGED)
                await _login(second, "Fixture", _NEXT)
                page = await first.get("/people")
                assert page.status_code == 200
                assert server.list_pages == [1, 2, 3]
                assert "1 saved person is no longer available" in page.text
                assert str(stale) not in page.text
                assert "Person Hidden" not in page.text and "Unnamed person" not in page.text
                assert page.text.index("Person &lt;A&gt;") < page.text.index("person a")
                assert page.text.index("person a") < page.text.index("Person B")
                assert 'alt="Person B" loading="lazy"' in page.text
                unnamed = await first.get("/people?include_unnamed=true")
                assert "Unnamed person" in unnamed.text and "Person Hidden" not in unnamed.text
                with engine.connect() as db:
                    assert db.scalar(sa.select(selected_people.c.person_id)) == stale
                pick_a = str(_PERSON_IDS[0])
                pick_b = str(_PERSON_IDS[2])
                saved = await first.post(
                    "/people",
                    data={"person_id": pick_a, "csrf_token": _csrf(page)},
                    headers=_browser(page),
                )
                assert saved.status_code == 303
                a_page = await first.get("/people")
                assert "no longer available" not in a_page.text
                assert f'value="{pick_a}" checked' in a_page.text
                b_page = await second.get("/people?user_id=1")
                assert f'value="{pick_a}" checked' not in b_page.text
                saved = await second.post(
                    "/people",
                    data={"person_id": pick_b, "csrf_token": _csrf(b_page), "user_id": "1"},
                    headers=_browser(b_page),
                )
                assert saved.status_code == 303
                assert f'value="{pick_a}" checked' in (await first.get("/people")).text
                assert f'value="{pick_b}" checked' in (await second.get("/people")).text

        asyncio.run(run())
        with engine.connect() as db:
            actual = db.execute(
                sa.select(selected_people.c.user_id, selected_people.c.person_id)
            ).all()
            assert set(actual) == {(1, _PERSON_IDS[0]), (2, _PERSON_IDS[2])}
    finally:
        engine.dispose()


def test_people_post_csrf_limit_and_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _people_app(tmp_path, monkeypatch)

    async def run() -> None:
        async with _running(app) as client:
            await _login(client, "Fixture", _NEXT)
            page = await client.get("/people")
            number_of_calls = len(server.paths)
            headers = _browser(page)
            values = {"person_id": [str(UUID(int=i, version=4)) for i in range(26)]}
            denied = await client.post("/people", data=values, headers=headers)
            assert denied.status_code == 403
            values["csrf_token"] = [_csrf(page)]
            denied = await client.post(
                "/people", data=values, headers={**headers, "Origin": "https://elsewhere.invalid"}
            )
            assert denied.status_code == 403
            denied = await client.post("/people", data=values, headers=headers)
            assert denied.status_code == 422
            assert 'role="alert">Choose at most 25 people.' in denied.text
            assert len(server.paths) == number_of_calls + 3

            server.clock += 60
            number_of_calls = len(server.paths)
            server.account = UUID(int=403, version=4)
            failed = await client.get("/people")
            assert failed.status_code == 503 and "account changed" in failed.text
            assert server.paths[number_of_calls:] == ["/api/users/me"]

    asyncio.run(run())


def test_thumbnail_proxy_validates_auth_uuid_type_and_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    app, server = _people_app(tmp_path, monkeypatch, immich_max_download_bytes=len(_PNG))
    url = f"/people/{_PERSON_IDS[0]}/thumbnail"

    async def run() -> None:
        async with _running(app) as client:
            assert (await client.get(url)).status_code == 401
            assert server.paths == []
            await _login(client, "Fixture", _NEXT)
            assert (await client.get("/people/not-a-uuid/thumbnail")).status_code == 422
            assert server.paths == []
            result = await client.get(url)
            assert result.status_code == 200 and result.content == _PNG
            assert result.headers["content-type"] == "image/png"
            assert result.headers["cache-control"] == "private, max-age=300"
            assert result.headers["vary"] == "Cookie"
            assert result.headers["x-content-type-options"] == "nosniff"
            server.status = 404
            assert (await client.get(url)).status_code == 404
            server.status = 200
            server.mime = "text/html"
            server.content = b"<p>Synthetic upstream body</p>"
            unsafe = await client.get(url)
            assert unsafe.status_code == 502
            server.mime = "image/png"
            server.content = _PNG + b"x"
            oversized = await client.get(url)
            assert oversized.status_code == 502
            assert unsafe.json() == oversized.json() == {"detail": "Could not load thumbnail."}
            assert all(
                secret not in caplog.text + unsafe.text + oversized.text
                for secret in ("immich.example.invalid", "synthetic-key", "Synthetic upstream body")
            )
            server.clock += 60
            server.account = UUID(int=403, version=4)
            server.paths.clear()
            assert (await client.get(url)).status_code == 502
            assert server.paths == ["/api/users/me"]

    asyncio.run(run())


def test_people_save_preserves_unscanned_and_filtered_saved_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = _people_app(tmp_path, monkeypatch)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                selected_people.insert(),
                [
                    {"user_id": 2, "person_id": _PERSON_IDS[1], "position": 0},
                    {"user_id": 2, "person_id": _PERSON_IDS[2], "position": 1},
                ],
            )
        monkeypatch.setattr("app.services.people._MAX_SCANNED", 2)

        async def run() -> None:
            async with _running(app) as client:
                await _login(client, "Fixture", _NEXT)
                page = await client.get("/people")
                assert "Only part of the people list" in page.text
                assert "no longer available" not in page.text
                saved = await client.post(
                    "/people",
                    data={"csrf_token": _csrf(page), "person_id": str(_PERSON_IDS[0])},
                    headers=_browser(page),
                )
                assert saved.status_code == 303

        asyncio.run(run())
        with engine.connect() as db:
            assert db.scalars(
                sa.select(selected_people.c.person_id).order_by(selected_people.c.position)
            ).all() == list(_PERSON_IDS[:3])
    finally:
        engine.dispose()


def test_thumbnail_burst_shares_pool_and_identity_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _people_app(tmp_path, monkeypatch)
    url = f"/people/{_PERSON_IDS[0]}/thumbnail"

    async def run() -> None:
        async with _running(app) as client:
            assert (await _login(client, "Fixture", _NEXT)).status_code == 303
            responses = await asyncio.gather(*(client.get(url) for _ in range(60)))
            assert all(response.status_code == 200 for response in responses)
            assert len(server.paths) == 61
            assert server.paths.count("/api/users/me") == 1
            assert 1 < server.peak <= _CONCURRENCY
            assert [app.state.immich_client] == server.clients
            assert not server.closed

            server.clock += 60
            server.account = UUID(int=403, version=4)
            assert (await client.get(url)).status_code == 502
            assert server.paths[-1] == "/api/users/me"
            server.identity_status = 401
            assert (await client.get(url)).status_code == 502
            assert server.paths[-2:] == ["/api/users/me"] * 2
            server.identity_status = 200
            server.account = _DIRECTORY_ACCOUNT
            assert (await client.get(url)).status_code == 200
            assert server.paths.count("/api/users/me") == 4
        assert server.closed and app.state.immich_client is None

    asyncio.run(run())


def test_people_post_errors_render_html_and_preserve_valid_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _people_app(tmp_path, monkeypatch)

    async def run() -> None:
        async with _running(app) as client:
            await _login(client, "Fixture", _NEXT)
            page = await client.get("/people")
            headers = _browser(page)
            person = str(_PERSON_IDS[0])
            values = {"csrf_token": _csrf(page), "person_id": [person, "<invalid-uuid>"]}
            invalid = await client.post("/people", data=values, headers=headers)
            assert invalid.status_code == 422 and "Select valid people." in invalid.text
            assert f'value="{person}" checked' in invalid.text
            values["person_id"] = [person] * 26
            over_limit = await client.post("/people", data=values, headers=headers)
            assert over_limit.status_code == 422 and "Choose at most 25 people." in over_limit.text
            assert f'value="{person}" checked' in over_limit.text
            values["person_id"] = [person]
            server.list_status = 403
            upstream = await client.post("/people", data=values, headers=headers)
            assert upstream.status_code == 502 and "Could not save people." in upstream.text
            server.clock += 60
            server.account = UUID(int=403, version=4)
            mismatch = await client.post("/people", data=values, headers=headers)
            assert mismatch.status_code == 503 and "account changed" in mismatch.text
            for response in (invalid, over_limit, upstream, mismatch):
                assert response.headers["content-type"].startswith("text/html")
                assert 'role="alert"' in response.text
                for detail in (
                    "Synthetic upstream body",
                    "synthetic-key",
                    "immich.example.invalid",
                    "<invalid-uuid>",
                ):
                    assert detail not in response.text

    asyncio.run(run())


def test_failed_thumbnail_identity_refresh_is_shared_then_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _people_app(tmp_path, monkeypatch)
    original = server.handle
    server.identity_status = 503
    url = f"/people/{_PERSON_IDS[0]}/thumbnail"
    failures: list[ImmichError] = []

    async def slow(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/users/me"
        await asyncio.sleep(0.1)
        return await original(request)

    async def observe(client: ImmichClient, engine: Engine) -> None:
        try:
            await require_immich_identity(client, engine)
        except ImmichError as error:
            failures.append(error)
            raise

    monkeypatch.setattr(server, "handle", slow)
    monkeypatch.setattr("app.core.people_web.require_immich_identity", observe)

    async def run() -> None:
        async with _running(app) as client:
            assert (await _login(client, "Fixture", _NEXT)).status_code == 303
            start = perf_counter()
            async with asyncio.timeout(4):
                responses = await asyncio.gather(*(client.get(url) for _ in range(8)))
            assert perf_counter() - start < 4
            assert all(response.status_code == 502 for response in responses)
            assert server.paths == ["/api/users/me"] * 3
            assert len(failures) == len({id(error) for error in failures}) == 8
            assert all(type(error) is ImmichUnavailableError for error in failures)
            assert all(str(error) == "Could not verify the Immich account." for error in failures)
            assert (await client.get(url)).status_code == 502
            assert server.paths == ["/api/users/me"] * 6

    asyncio.run(run())


def test_cancelled_initiator_does_not_cancel_shared_identity_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _people_app(tmp_path, monkeypatch)
    original = server.handle
    url = f"/people/{_PERSON_IDS[0]}/thumbnail"

    async def run() -> None:
        checking = asyncio.Event()
        waiters_joined = asyncio.Event()
        release = asyncio.Event()
        refreshes = callers = 0

        async def pause_identity(request: httpx.Request) -> httpx.Response:
            nonlocal refreshes
            if request.url.path == "/api/users/me":
                refreshes += 1
                checking.set()
                await release.wait()
            return await original(request)

        async def observe(client: ImmichClient, engine: Engine) -> None:
            nonlocal callers
            callers += 1
            if callers == 3:
                waiters_joined.set()
            await require_immich_identity(client, engine)

        monkeypatch.setattr(server, "handle", pause_identity)
        monkeypatch.setattr("app.core.people_web.require_immich_identity", observe)
        async with asyncio.timeout(5), _running(app) as client:
            assert (await _login(client, "Fixture", _NEXT)).status_code == 303
            initiator = asyncio.create_task(client.get(url))
            await checking.wait()
            waiters = [asyncio.create_task(client.get(url)) for _ in range(2)]
            await waiters_joined.wait()
            initiator.cancel()
            with pytest.raises(asyncio.CancelledError):
                await initiator
            release.set()
            assert all(response.status_code == 200 for response in await asyncio.gather(*waiters))
            assert (await client.get(url)).status_code == 200
            assert refreshes == 1

    asyncio.run(run())


_CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def _gallery_asset(number: int) -> dict[str, object]:
    capture = f"2024-01-01T00:{number // 60:02d}:{number % 60:02d}Z"
    return {
        "id": str(UUID(int=1000 + number, version=4)),
        "ownerId": str(_DIRECTORY_ACCOUNT),
        "type": "IMAGE",
        "visibility": "timeline",
        "isTrashed": False,
        "localDateTime": capture,
        "fileCreatedAt": capture,
        "checksum": "synthetic-checksum",
        "isEdited": False,
        "width": 120,
        "height": 80,
        "duration": None,
        "thumbhash": None,
        "people": [
            {"id": str(_PERSON_IDS[0]), "isHidden": False, "name": "Person <A>"},
            {"id": str(_PERSON_IDS[1]), "isHidden": True, "name": "Person Hidden"},
        ],
    }


class _GalleryServer:
    def __init__(self, people: _PeopleServer) -> None:
        self.people = people
        self.assets = [_gallery_asset(index) for index in range(63, 0, -1)]
        self.search_status = 200
        self.mime = "image/png"
        self.media = _PNG
        self.original = _PNG
        self.calls: list[str] = []
        self.sizes: list[str] = []
        self.searches: list[dict[str, object]] = []
        self.people_respond = people.respond

    def respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        if path == "/api/server/version":
            return httpx.Response(
                200, json={"major": 3, "minor": 4, "patch": 2, "prerelease": None}
            )
        if path == "/api/search/metadata":
            if self.search_status != 200:
                return httpx.Response(
                    self.search_status, content=b"private upstream detail synthetic-key"
                )
            self.searches.append(json.loads(request.content))
            return httpx.Response(
                200, json={"assets": {"items": self.assets, "nextCursor": None, "nextPage": None}}
            )
        if path.startswith("/api/assets/"):
            if path.endswith("/original"):
                assert request.url.params["edited"] == "true"
                return httpx.Response(200, content=self.original)
            assert path.endswith("/thumbnail")
            UUID(path.split("/")[3])
            self.sizes.append(request.url.params["size"])
            return httpx.Response(200, content=self.media, headers={"content-type": self.mime})
        return self.people_respond(request)


def _gallery_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **values: object
) -> tuple[FastAPI, _GalleryServer]:
    app, people = _people_app(tmp_path, monkeypatch, **values)
    gallery = _GalleryServer(people)
    monkeypatch.setattr(people, "respond", gallery.respond)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                selected_people.insert().values(user_id=1, person_id=_PERSON_IDS[0], position=0)
            )
    finally:
        engine.dispose()
    return app, gallery


def _ids(page: httpx.Response, field: str = "visible_id") -> list[str]:
    return re.findall(rf'name="{field}" value="([^"]+)"', page.text)


def _gallery_html(page: httpx.Response, status: int = 200) -> None:
    assert page.status_code == status and page.headers["content-type"].startswith("text/html")
    assert page.headers["content-security-policy"] == _CSP
    assert "<script" not in page.text and "style=" not in page.text


async def _search_gallery(client: httpx.AsyncClient, **overrides: str) -> httpx.Response:
    page = await client.get("/search")
    _gallery_html(page)
    return await client.post(
        "/search",
        headers=_browser(page),
        data={
            "month": "1",
            "moment_minutes": "0",
            "start_year": "2024",
            "end_year": "2024",
            "exclude_current_year": "yes",
            "csrf_token": _csrf(page),
            **overrides,
        },
    )


async def _start_review(client: httpx.AsyncClient, **options: str) -> str:
    search = await _search_gallery(client, **options)
    assert search.status_code == 303
    location = httpx.URL(search.headers["location"])
    assert location.path == "/review"
    return location.params["run_id"]


async def _selection(
    client: httpx.AsyncClient,
    page: httpx.Response,
    action: str,
    checked: list[str] | None = None,
    *,
    run_id: str | None = None,
    **navigation: str,
) -> httpx.Response:
    target = str(page.url.copy_with(path="/review/selection"))
    return await client.post(
        target,
        headers=_browser(page),
        data={
            "csrf_token": _csrf(page),
            "run_id": run_id or _ids(page, "run_id")[0],
            "action": action,
            "visible_id": _ids(page),
            "selected_id": checked or [],
            **navigation,
        },
    )


def test_saved_search_rename_delete_and_owner_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = _gallery_app(tmp_path, monkeypatch)

    async def run() -> None:
        async with _running(app) as owner, _client(app) as other:
            assert (await _login(owner)).status_code == 303
            assert (await _change(owner, _INITIAL, _CHANGED)).status_code == 303
            assert (await _login(other, "Fixture", _NEXT)).status_code == 303
            run_id = await _start_review(owner, start_year="2020", moment_minutes="15")
            review_path = f"/review?run_id={run_id}"
            gallery = await owner.get(review_path)
            assert "January, 2020\u20132024, 1 person" in gallery.text
            assert "15 minutes" in gallery.text
            yours = await other.get("/searches")
            _gallery_html(yours)
            assert run_id not in yours.text
            _gallery_html(await other.get(review_path), 404)

            for action in ("rename", "delete"):
                path = f"/searches/{run_id}/{action}"
                assert (await owner.post(path, headers=_browser(gallery))).status_code == 403
                response = await other.post(
                    path,
                    headers=_browser(yours),
                    data={"csrf_token": _csrf(yours), "name": "Other", "confirmed": "yes"},
                )
                _gallery_html(response, 404)

            rename_path = f"/searches/{run_id}/rename"
            renamed = await owner.post(
                rename_path,
                headers=_browser(gallery),
                data={"csrf_token": _csrf(gallery), "name": "   Winter <photos>   "},
            )
            assert renamed.status_code == 303 and renamed.headers["location"] == review_path
            named = await owner.get("/searches")
            assert "Winter &lt;photos&gt;" in named.text and review_path in named.text
            too_long = await owner.post(
                rename_path,
                headers=_browser(gallery),
                data={"csrf_token": _csrf(gallery), "name": "a" * 101},
            )
            _gallery_html(too_long, 422)

            later = await _start_review(owner, month="2")
            delete_path = f"/searches/{run_id}/delete"
            gallery = await owner.get(review_path)
            assert f'<a href="{delete_path}">Delete search</a>' in gallery.text
            _gallery_html(await other.get(delete_path), 404)
            confirm = await owner.get(delete_path)
            _gallery_html(confirm)
            assert "<h1>Delete Winter &lt;photos&gt;?</h1>" in confirm.text
            cancel = re.search(r'<a href="([^"]+)">Cancel</a>', confirm.text)
            assert cancel is not None and cancel[1] == review_path
            _gallery_html(await owner.get(cancel[1]))
            _gallery_html(
                await owner.post(
                    delete_path, headers=_browser(gallery), data={"csrf_token": _csrf(gallery)}
                ),
                400,
            )
            _gallery_html(await owner.get(review_path))
            confirm = await owner.get(delete_path)
            assert 'name="confirmed" value="yes"' in confirm.text
            deleted = await owner.post(
                delete_path,
                headers=_browser(confirm),
                data={"csrf_token": _csrf(confirm), "confirmed": "yes"},
            )
            assert deleted.status_code == 303 and deleted.headers["location"] == "/searches"
            _gallery_html(await owner.get(review_path), 404)
            current = await owner.get("/searches")
            assert run_id not in current.text and later in current.text
            _gallery_html(await owner.get(f"/review?run_id={later}"))

    asyncio.run(run())


def test_refresh_saved_search_merges_results_and_preserves_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch)

    def asset(number: int, minute: int, **fields: object) -> dict[str, object]:
        capture = f"2024-01-01T00:{minute:02d}:00Z"
        return {
            **_gallery_asset(number),
            "localDateTime": capture,
            "fileCreatedAt": capture,
            **fields,
        }

    dupe = str(UUID(int=99, version=4))
    kept = asset(1, 1, duplicateId=dupe)
    deselected = asset(2, 20)
    removed = asset(3, 30)
    untagged = asset(4, 40)
    server.assets = [untagged, removed, deselected, kept]
    near = asset(5, 2, isFavorite=True)
    duplicate = asset(6, 3, duplicateId=dupe)
    new_best = asset(7, 51, isFavorite=True)
    new_other = asset(8, 50)

    async def run() -> None:
        async with _running(app) as owner, _client(app) as other:
            assert (await _login(owner)).status_code == 303
            assert (await _change(owner, _INITIAL, _CHANGED)).status_code == 303
            assert (await _login(other, "Fixture", _NEXT)).status_code == 303
            run_id = await _start_review(owner, moment_minutes="5")
            url = f"/review?run_id={run_id}"
            page = await owner.get(url)
            assert len(server.searches) == 1
            assert (await _selection(owner, page, "save", [str(kept["id"])])).status_code == 303
            server.assets = [new_best, new_other, deselected, duplicate, near, kept]
            # A changed people preference must not affect the stored query.
            engine = create_database_engine(tmp_path)
            try:
                with engine.begin() as db:
                    db.execute(selected_people.delete().where(selected_people.c.user_id == 1))
            finally:
                engine.dispose()

            path = f"/searches/{run_id}/refresh"
            assert (await owner.post(path, headers=_browser(page))).status_code == 403
            other_page = await other.get("/searches")
            _gallery_html(
                await other.post(
                    path, headers=_browser(other_page), data={"csrf_token": _csrf(other_page)}
                ),
                404,
            )
            assert len(server.searches) == 1

            refreshed = await owner.post(
                path, headers=_browser(page), data={"csrf_token": _csrf(page)}
            )
            assert refreshed.status_code == 303
            current = await owner.get(refreshed.headers["location"])
            _gallery_html(current)
            assert current.url.params["run_id"] == run_id
            assert len(server.searches) == 2 and server.searches[0] == server.searches[1]
            assert "3 new, 2 removed" in current.text
            assert set(_ids(current)) == {
                str(photo["id"]) for photo in (kept, deselected, near, new_best, new_other)
            }
            assert set(_ids(await owner.get(f"{url}&filter=selected"))) == {
                str(photo["id"]) for photo in (kept, new_best)
            }
            assert (await _selection(owner, page, "save", [str(kept["id"])])).status_code == 409
            again = await owner.post(
                path, headers=_browser(current), data={"csrf_token": _csrf(current)}
            )
            done = await owner.get(again.headers["location"])
            assert "0 new, 0 removed" in done.text

    asyncio.run(run())


def test_refresh_limit_preserves_saved_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch, discovery_max_results=2)
    original = server.assets[:2]
    server.assets = original

    async def run() -> None:
        async with _running(app) as owner:
            await _login(owner)
            await _change(owner, _INITIAL, _CHANGED)
            run_id = await _start_review(owner)
            path = f"/review?run_id={run_id}"
            page = await owner.get(path)
            server.assets = [_gallery_asset(70), *original]
            response = await owner.post(
                f"/searches/{run_id}/refresh",
                headers=_browser(page),
                data={"csrf_token": _csrf(page)},
            )
            _gallery_html(response, 409)
            assert "Refresh reached a search limit" in response.text
            assert _ids(await owner.get(path)) == [str(photo["id"]) for photo in original]

    asyncio.run(run())


def test_refresh_during_export_preserves_export_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PIL")
    from PIL import Image

    app, server = _gallery_app(tmp_path, monkeypatch)
    originals = server.assets[:2]
    server.assets = originals
    entered, release = asyncio.Event(), asyncio.Event()
    downloaded: list[UUID] = []
    image = BytesIO()
    Image.new("RGB", (16, 16), "red").save(image, "PNG")

    async def download(client: ImmichClient, asset_id: UUID, *, edited: bool) -> bytes:
        downloaded.append(asset_id)
        entered.set()
        await release.wait()
        return image.getvalue()

    monkeypatch.setattr(ImmichClient, "download_original", download)

    async def run() -> None:
        async with asyncio.timeout(10), _running(app) as owner:
            await _login(owner)
            await _change(owner, _INITIAL, _CHANGED)
            run_id = await _start_review(owner)
            path = f"/review?run_id={run_id}"
            page = await owner.get(path)
            data = {"csrf_token": _csrf(page)}
            queued = await owner.post(
                "/exports",
                headers=_browser(page),
                data={**data, "run_id": run_id, "profile_id": "default"},
            )
            assert queued.status_code == 303
            try:
                await entered.wait()
                replacement = _gallery_asset(70)
                server.assets = [replacement]
                refreshed = await owner.post(
                    f"/searches/{run_id}/refresh", headers=_browser(page), data=data
                )
                assert refreshed.status_code == 303
                assert _ids(await owner.get(path)) == [str(replacement["id"])]
            finally:
                release.set()
            url = queued.headers["location"]
            while 'http-equiv="refresh"' in (await owner.get(url)).text:
                await asyncio.sleep(0.01)
            assert downloaded == [UUID(str(photo["id"])) for photo in originals]
            completed = await owner.get(url + "/download")
            assert completed.status_code == 200
            with ZipFile(BytesIO(completed.content)) as archive:
                assert archive.namelist() == ["0001.jpg", "0002.jpg"]

    asyncio.run(run())


def test_saved_search_cap_evicts_only_oldest_unnamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = _gallery_app(tmp_path, monkeypatch)
    engine = create_database_engine(tmp_path)
    query = DiscoveryQuery(user_id=1, person_ids=(_PERSON_IDS[0],), month=1)
    result = DiscoveryResult()

    async def run() -> None:
        async with _running(app) as owner:
            assert (await _login(owner)).status_code == 303
            assert (await _change(owner, _INITIAL, _CHANGED)).status_code == 303
            ids = [store_run(engine, query, 1, result) for _ in range(MAX_SAVED_SEARCHES)]
            assert rename_run(engine, 1, ids[0], "Keep oldest")
            other_id = store_run(engine, query.model_copy(update={"user_id": 2}), 1, result)
            added = UUID(await _start_review(owner))
            current = list_runs(engine, 1)
            assert len(current) == MAX_SAVED_SEARCHES
            assert {search.id for search in current} == set(ids) - {ids[1]} | {added}
            assert [search.id for search in list_runs(engine, 2)] == [other_id]
            for search in current:
                assert rename_run(engine, 1, search.id, search.name)
            refused = await _search_gallery(owner)
            _gallery_html(refused, 409)
            assert "Delete one before searching again." in refused.text
            assert {search.id for search in list_runs(engine, 1)} == {
                search.id for search in current
            }

    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_review_paging_selection_sort_preview_and_user_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch)

    async def run() -> None:
        async with _running(app) as user, _client(app) as other:
            await _login(user)
            await _change(user, _INITIAL, _CHANGED)
            await _login(other, "Fixture", _NEXT)
            user_run = await _start_review(user)
            page1 = await user.get(f"/review?run_id={user_run}&per_page=60")
            page2 = await user.get(f"/review?run_id={user_run}&page=2&per_page=60")
            _gallery_html(page1)
            _gallery_html(page2)
            assert "63 of 63 selected" in page1.text and "Page 1 of 2" in page1.text
            assert "Person &lt;A&gt;" in page1.text and "Person Hidden" not in page1.text
            assert 'loading="lazy" width="120" height="80"' in page1.text
            ids1, ids2 = _ids(page1), _ids(page2)
            assert len(ids1) == 60 and len(ids2) == 3 and not set(ids1) & set(ids2)
            assert (await _selection(user, page1, "save", ids1[1:])).status_code == 303
            assert (
                "62 of 63 selected"
                in (await user.get(f"/review?run_id={user_run}&page=2&per_page=60")).text
            )
            deselected = await user.get(f"/review?run_id={user_run}&filter=deselected&sort=oldest")
            assert "1 shown by filter" in deselected.text and _ids(deselected) == ids1[:1]
            ordered = await user.get(f"/review?run_id={user_run}&sort=oldest&filter=selected")
            assert _ids(ordered)[0] == ids2[-1] and "62 shown by filter" in ordered.text
            item_url = f"/review/items/{ids1[1]}?run_id={user_run}&sort=newest&filter=selected"
            peek = await user.get(item_url)
            _gallery_html(peek)
            assert "size=preview" in peek.text and 'rel="next"' in peek.text
            next_path = re.search(r'rel="next" href="([^"]+)"', peek.text)
            assert next_path is not None
            following = await user.get(next_path[1].replace("&amp;", "&"))
            assert 'rel="prev"' in following.text

            _gallery_html(await other.get(f"/review?run_id={user_run}"), 404)
            _gallery_html(await other.get(item_url), 404)
            upstream = list(server.calls)
            assert (
                await other.get(f"/review/items/{ids1[1]}/thumbnail?run_id={user_run}")
            ).status_code == 404
            assert server.calls == upstream
            other_search = await other.get("/search")
            forge = await other.post(
                "/review/selection",
                headers=_browser(other_search),
                data={
                    "csrf_token": _csrf(other_search),
                    "action": "save",
                    "run_id": _ids(page1, "run_id")[0],
                    "visible_id": ids1,
                    "selected_id": [ids1[0]],
                },
            )
            _gallery_html(forge, 404)
            forward_forged = await _selection(user, page2, "save", [ids1[0]])
            _gallery_html(forward_forged, 409)
            assert (
                "62 of 63 selected"
                in (await user.get(f"/review?run_id={user_run}&per_page=60")).text
            )
            assert (await _selection(user, page2, "deselect_all")).status_code == 303
            assert (
                "0 of 63 selected"
                in (await user.get(f"/review?run_id={user_run}&filter=selected")).text
            )
            assert (await _selection(user, page2, "select_all")).status_code == 303
            assert (
                "63 of 63 selected"
                in (await user.get(f"/review?run_id={user_run}&per_page=60")).text
            )
            assert len(server.searches) == 1
            _gallery_html(await user.get(f"/review?run_id={user_run}&sort=custom"), 422)
            assert (await user.post("/review/selection")).status_code == 403

    asyncio.run(run())


def test_review_shuffle_thumbnail_hardening_and_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch, immich_max_download_bytes=len(_PNG))
    seed_values = iter(UUID(int=i, version=4) for i in range(300, 310))
    monkeypatch.setattr("app.services.review.uuid4", lambda: next(seed_values))
    engine = create_database_engine(tmp_path)

    async def run() -> None:
        async with _running(app) as user:
            await _login(user)
            await _change(user, _INITIAL, _CHANGED)
            user_run = await _start_review(user)
            random1 = await user.get(f"/review?run_id={user_run}&per_page=60&sort=random")
            random2 = await user.get(f"/review?run_id={user_run}&per_page=60&sort=random&page=2")
            original = _ids(random1) + _ids(random2)
            assert len(set(original)) == 63
            assert _ids(
                await user.get(f"/review?run_id={user_run}&per_page=60&sort=random")
            ) == _ids(random1)
            assert _ids(
                await user.get(f"/review?run_id={user_run}&per_page=60&sort=random&page=2")
            ) == _ids(random2)
            assert (await _selection(user, random1, "shuffle")).status_code == 303
            shuffled = _ids(
                await user.get(f"/review?run_id={user_run}&per_page=60&sort=random")
            ) + _ids(await user.get(f"/review?run_id={user_run}&per_page=60&sort=random&page=2"))
            assert shuffled != original and set(shuffled) == set(original)
            calls = list(server.calls)
            assert (await user.get(f"/review/items/{_PERSON_IDS[0]}/thumbnail")).status_code == 404
            assert (await user.get("/review/items/invalid/thumbnail")).status_code == 422
            assert server.calls == calls

            url = f"/review/items/{original[0]}/thumbnail?run_id={user_run}"
            image = await user.get(url + "&size=preview")
            assert image.status_code == 200 and image.content == _PNG
            assert image.headers["content-type"] == "image/png"
            assert image.headers["cache-control"] == "private, max-age=300"
            assert image.headers["x-content-type-options"] == "nosniff"
            assert image.headers["vary"] == "Cookie" and server.sizes == ["preview"]
            server.mime = "text/html"
            server.media = b"private"
            assert (await user.get(url)).json() == {"detail": "Could not load thumbnail."}
            server.mime = "image/png"
            server.media = _PNG + b"x"
            assert (await user.get(url)).status_code == 502
            server.assets = [_gallery_asset(200)]
            second_run = await _start_review(user)
            calls = list(server.calls)
            assert (await user.get(url.replace(user_run, second_run))).status_code == 404
            assert server.calls == calls
            assert (await _selection(user, random1, "deselect_all")).status_code == 303

            with engine.begin() as db:
                assert db.scalar(sa.select(sa.func.count()).select_from(review_runs)) == 2
                assert db.scalar(sa.select(sa.func.count()).select_from(review_items)) == 64
                db.execute(
                    review_runs.update().values(created_at=datetime.now(UTC) - timedelta(hours=25))
                )
            earlier = await user.get(f"/review?run_id={user_run}")
            _gallery_html(earlier)
            assert "0 of 63 selected" in earlier.text
            _gallery_html(await user.get(f"/review?run_id={second_run}"))

    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_search_html_errors_and_result_cap_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch, discovery_max_results=1)

    async def run() -> None:
        async with _running(app) as user, _client(app) as other:
            await _login(user)
            await _change(user, _INITIAL, _CHANGED)
            await _login(other, "Fixture", _NEXT)
            _gallery_html(await _search_gallery(other), 422)
            invalid = await _search_gallery(user, start_year="2024", end_year="2023")
            _gallery_html(invalid, 422)
            assert 'value="2023"' in invalid.text
            assert (await user.post("/search")).status_code == 403
            server.search_status = 403
            unavailable = await _search_gallery(user)
            _gallery_html(unavailable, 502)
            assert "private upstream detail" not in unavailable.text
            assert "synthetic-key" not in caplog.text + unavailable.text
            server.people.clock += 60
            server.people.account = UUID(int=77, version=4)
            _gallery_html(await _search_gallery(user), 503)
            server.people.account = _DIRECTORY_ACCOUNT
            server.search_status = 200
            user_run = await _start_review(user)
            page = await user.get(f"/review?run_id={user_run}")
            _gallery_html(page)
            assert "Showing the newest 1 matching photo." in page.text

    asyncio.run(run())


def test_review_navigation_saves_page_and_validates_the_current_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch)

    async def run() -> None:
        async with _running(app) as user:
            await _login(user)
            await _change(user, _INITIAL, _CHANGED)
            user_run = await _start_review(user)
            page = await user.get(f"/review?run_id={user_run}&per_page=60")
            assert 'name="goto_page" value="2">Next page</button>' in page.text
            assert "Save changes before opening a preview." in page.text
            ids = _ids(page)
            next_page = await _selection(user, page, "", ids[1:], goto_page="2")
            assert next_page.status_code == 303
            page2 = await user.get(next_page.headers["location"])
            assert page2.url.params["page"] == "2"
            assert "62 of 63 selected" in page2.text
            previous = await _selection(user, page2, "", _ids(page2), goto_page="1")
            page = await user.get(previous.headers["location"])
            assert f'value="{ids[0]}" checked' not in page.text

            invalid = await _selection(
                user, page, "apply_view", [], target_sort="wrong", target_filter="deselected"
            )
            _gallery_html(invalid, 422)
            assert (
                "62 of 63 selected"
                in (await user.get(f"/review?run_id={user_run}&per_page=60")).text
            )
            applied = await _selection(
                user,
                page,
                "apply_view",
                ids[2:],
                target_sort="oldest",
                target_filter="deselected",
            )
            assert applied.status_code == 303
            filtered = await user.get(applied.headers["location"])
            assert filtered.url.params["page"] == "1"
            assert filtered.url.params["sort"] == "oldest"
            assert "61 of 63 selected" in filtered.text and "2 shown by filter" in filtered.text
            assert set(_ids(filtered)) == set(ids[:2])

            stale = await user.get(f"/review?run_id={user_run}&filter=selected")
            updated = await _selection(user, filtered, "save", [ids[0]])
            assert updated.status_code == 303
            refused = await _selection(user, stale, "", [], goto_page="2")
            _gallery_html(refused, 409)
            assert (
                "62 of 63 selected"
                in (await user.get(f"/review?run_id={user_run}&per_page=60")).text
            )

            page = await user.get(f"/review?run_id={user_run}&per_page=60")
            oversized = await _selection(
                user, page, "save", [asset for asset in ids if asset != ids[1]], goto_page="10000"
            )
            assert oversized.status_code == 303
            last = await user.get(oversized.headers["location"], follow_redirects=True)
            assert last.status_code == 200 and last.url.params["page"] == "2"
            assert "62 of 63 selected" in last.text
            assert len(server.searches) == 1

    asyncio.run(run())


def test_preview_selection_toggle_stays_on_preview_and_rejects_foreign_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch)
    engine = create_database_engine(tmp_path)
    try:
        with engine.begin() as db:
            db.execute(
                selected_people.insert().values(user_id=2, person_id=_PERSON_IDS[0], position=0)
            )
    finally:
        engine.dispose()

    async def run() -> None:
        async with _running(app) as user, _client(app) as other:
            await _login(user)
            await _change(user, _INITIAL, _CHANGED)
            await _login(other, "Fixture", _NEXT)
            user_run = await _start_review(user)
            gallery = await user.get(f"/review?run_id={user_run}&filter=selected")
            asset = _ids(gallery)[0]
            target = f"/review/items/{asset}?run_id={user_run}&filter=selected&sort=newest&page=1"
            preview = await user.get(target)
            _gallery_html(preview)
            data = {
                "csrf_token": _csrf(preview),
                "run_id": _ids(preview, "run_id")[0],
                "action": "deselect",
            }
            assert "Deselect this photo" in preview.text
            assert (await user.post(target, data=data)).status_code == 403
            toggle = await user.post(target, headers=_browser(preview), data=data)
            assert toggle.status_code == 303
            assert toggle.headers["location"].split("?")[0] == target.split("?")[0]
            same = await user.get(toggle.headers["location"])
            _gallery_html(same)
            assert same.url.params["filter"] == "selected"
            assert "Select this photo" in same.text and 'rel="next"' in same.text
            assert len(_ids(await user.get(f"/review?run_id={user_run}&filter=deselected"))) == 1

            server.assets = [_gallery_asset(200)]
            other_run = await _start_review(other)
            other_page = await other.get(f"/review?run_id={other_run}")
            calls = list(server.calls)
            forged = await other.post(
                target,
                headers=_browser(other_page),
                data={
                    "csrf_token": _csrf(other_page),
                    "run_id": _ids(other_page, "run_id")[0],
                    "action": "select",
                },
            )
            _gallery_html(forged, 404)
            assert server.calls == calls
            assert len(_ids(await user.get(f"/review?run_id={user_run}&filter=deselected"))) == 1

            retoggle = await user.post(
                str(same.url),
                headers=_browser(same),
                data={**data, "csrf_token": _csrf(same), "action": "select"},
            )
            assert retoggle.status_code == 303
            assert "63 of 63 selected" in (await user.get(f"/review?run_id={user_run}")).text

    asyncio.run(run())


def test_permanent_exclusion_restore_and_owner_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = _gallery_app(tmp_path, monkeypatch)

    async def run() -> None:
        async with _running(app) as first, _client(app) as other:
            await _login(first)
            await _change(first, _INITIAL, _CHANGED)
            await _login(other, "Fixture", _NEXT)
            first_run = await _start_review(first)
            page = await first.get(f"/review?run_id={first_run}")
            asset = _ids(page)[0]
            preview = await first.get(f"/review/items/{asset}?run_id={first_run}")
            response = await first.post(
                f"/review/items/{asset}/exclude",
                headers=_browser(preview),
                data={"csrf_token": _csrf(preview), "run_id": _ids(preview, "run_id")[0]},
            )
            assert response.status_code == 303
            first_run = await _start_review(first)
            assert asset not in _ids(await first.get(f"/review?run_id={first_run}"))
            manage = await first.get("/exclusions")
            assert asset in manage.text
            assert (await first.get(f"/review/items/{asset}/thumbnail")).status_code == 200
            assert (await other.get(f"/review/items/{asset}/thumbnail")).status_code == 404
            theirs = await other.get("/exclusions")
            assert asset not in theirs.text
            path = f"/exclusions/{asset}/restore"
            assert (
                await other.post(path, headers=_browser(theirs), data={"csrf_token": _csrf(theirs)})
            ).status_code == 404
            assert (
                await first.post(path, headers=_browser(manage), data={"csrf_token": _csrf(manage)})
            ).status_code == 303
            first_run = await _start_review(first)
            assert asset in _ids(await first.get(f"/review?run_id={first_run}"))

    asyncio.run(run())


def test_export_profiles_and_metadata_are_per_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = _gallery_app(tmp_path, monkeypatch)

    async def run() -> None:
        async with _running(app) as first, _client(app) as other:
            await _login(first)
            await _change(first, _INITIAL, _CHANGED)
            await _login(other, "Fixture", _NEXT)
            page = await first.get("/profiles")
            fields = {
                "csrf_token": _csrf(page),
                "name": "Synthetic frame",
                "resolution": "800x480",
                "jpeg_quality": "90",
                "resize_mode": "blur",
                "background_color": "#112233",
                "prefer_edited": "yes",
            }
            assert (
                await first.post("/profiles", headers=_browser(page), data=fields)
            ).status_code == 303
            assert "Synthetic frame" in (await first.get("/profiles")).text
            theirs = await other.get("/profiles")
            assert "Synthetic frame" not in theirs.text
            assert (
                await other.post(
                    "/profiles/1/delete",
                    headers=_browser(theirs),
                    data={"csrf_token": _csrf(theirs)},
                )
            ).status_code == 404
            settings_page = await first.get("/settings")
            assert (
                await first.post(
                    "/settings",
                    headers=_browser(settings_page),
                    data={"csrf_token": _csrf(settings_page), "keep_camera": "yes"},
                )
            ).status_code == 303
            assert 'name="keep_camera" value="yes" checked' in (await first.get("/settings")).text
            assert (
                'name="keep_camera" value="yes" checked' not in (await other.get("/settings")).text
            )

    asyncio.run(run())


def test_export_failure_text_covers_every_stored_code(tmp_path: Path) -> None:
    initialize_database(tmp_path)
    engine = create_database_engine(tmp_path)
    try:
        constraints = sa.inspect(engine).get_check_constraints("export_asset_failures")
    finally:
        engine.dispose()
    reason_check = next(
        constraint["sqltext"]
        for constraint in constraints
        if constraint["name"] == "ck_export_asset_failures_reason"
    )
    codes = set(re.findall(r"'([a-z_]+)'", reason_check))
    assert codes and codes == FAILURE_TEXT.keys()
    assert all(text.strip() and code not in text for code, text in FAILURE_TEXT.items())


@pytest.mark.parametrize(
    ("byte_limit", "fail_one"), [(2 * 1024**3, False), (100, False), (2 * 1024**3, True)]
)
def test_export_zip_progress_and_owner_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    byte_limit: int,
    fail_one: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pytest.importorskip("PIL")
    from PIL import Image

    app, server = _gallery_app(tmp_path, monkeypatch, max_export_bytes=byte_limit)
    source = BytesIO()
    Image.new("RGB", (96, 72), "red").save(source, "PNG")
    server.original = source.getvalue()
    server.assets = server.assets[:2]
    engine = create_database_engine(tmp_path)

    failed_id = str(server.assets[0]["id"])
    original = ImmichClient.download_original

    async def download(client: ImmichClient, asset_id: UUID, *, edited: bool) -> bytes:
        if str(asset_id) == failed_id:
            return b"synthetic private invalid image"
        return await original(client, asset_id, edited=edited)

    if fail_one:
        monkeypatch.setattr(ImmichClient, "download_original", download)

    async def run() -> None:
        async with _running(app) as owner, _client(app) as other:
            await _login(owner)
            await _change(owner, _INITIAL, _CHANGED)
            await _login(other, "Fixture", _NEXT)
            owner_run = await _start_review(owner)
            gallery = await owner.get(f"/review?run_id={owner_run}")
            queued = await owner.post(
                "/exports",
                headers=_browser(gallery),
                data={
                    "csrf_token": _csrf(gallery),
                    "run_id": _ids(gallery, "run_id")[0],
                    "profile_id": "default",
                },
            )
            assert queued.status_code == 303
            url = queued.headers["location"]
            _gallery_html(await other.get(url), 404)
            async with asyncio.timeout(10):
                while True:
                    job = await owner.get(url)
                    if 'http-equiv="refresh"' not in job.text:
                        break
                    await asyncio.sleep(0.01)
            assert "1920" in (await owner.get("/profiles")).text
            if byte_limit == 100:
                assert "exceeds the configured ZIP byte limit" in job.text
                _gallery_html(await owner.get(url + "/download"), 404)
                assert not list((tmp_path / "exports").iterdir())
                return
            assert "2 of 2 processed" in job.text
            if fail_one:
                assert "1 photo failed" in job.text and "decode_failed" not in job.text
                assert "Could not be read as an image (often HEIC or a damaged file)." in job.text
                assert f"Export asset {failed_id} failed: decode_failed" in caplog.text
                assert "synthetic private invalid image" not in caplog.text + job.text
                export_id = url.rsplit("/", 1)[-1]
                preview_url = f"/review/items/{failed_id}?export_id={export_id}"
                assert f'href="{preview_url}&amp;run_id={owner_run}"' in job.text
                _gallery_html(await owner.get(f"/review/items/{failed_id}?run_id={owner_run}"))
                assert failed_id not in (await other.get(url)).text
            else:
                assert "0 photos failed" in job.text
            deleted = await owner.post(
                f"/searches/{owner_run}/delete",
                headers=_browser(gallery),
                data={"csrf_token": _csrf(gallery), "confirmed": "yes"},
            )
            assert deleted.status_code == 303
            _gallery_html(await owner.get(f"/review?run_id={owner_run}"), 404)
            if fail_one:
                summary = await owner.get(url)
                assert f'href="{preview_url}"' in summary.text
                fallback = await owner.get(preview_url)
                _gallery_html(fallback)
                assert f"export_id={export_id}" in fallback.text
                _gallery_html(await other.get(preview_url), 404)
            download = await owner.get(url + "/download")
            assert download.status_code == 200
            _gallery_html(await other.get(url + "/download"), 404)
            for invalid_id, expected in (("invalid", 422), ("%2e%2e%2fsynthetic", 404)):
                invalid = await owner.get(f"/exports/{invalid_id}/download")
                assert invalid.status_code == expected
                assert invalid.headers["content-type"] != "application/zip"
            assert (
                download.headers["content-disposition"]
                == 'attachment; filename="immich-memories.zip"'
            )
            assert download.headers["cache-control"] == "private, no-store"
            with ZipFile(BytesIO(download.content)) as archive:
                assert archive.namelist() == (
                    ["0001.jpg"] if fail_one else ["0001.jpg", "0002.jpg"]
                )
                for entry in archive.infolist():
                    assert entry.compress_type == ZIP_STORED
                    with Image.open(BytesIO(archive.read(entry))) as photo:
                        assert photo.size == (2560, 1440)
            with engine.begin() as db:
                job_id = UUID(url.rsplit("/", 1)[-1])
                assert db.scalar(
                    sa.select(export_jobs.c.review_run_id).where(export_jobs.c.id == job_id)
                ) == UUID(owner_run)
            archive_path = tmp_path / "exports" / f"{job_id}.zip"
            history = await owner.get("/exports")
            _gallery_html(history)
            assert f'href="{url}/download"' in history.text
            assert ("1 of 2 exported, 1 failed" if fail_one else "2 of 2 exported") in history.text
            info = ExportManager(load_settings(data_dir=tmp_path), engine).info(1, job_id)
            assert info is not None and info.output_bytes == archive_path.stat().st_size
            theirs = await other.get("/exports")
            assert "You have no exports yet." in theirs.text and url not in theirs.text
            _gallery_html(await other.get(url + "/delete"), 404)
            confirmed = {"csrf_token": _csrf(theirs), "confirmed": "yes"}
            stolen = await other.post(url + "/delete", headers=_browser(theirs), data=confirmed)
            assert stolen.status_code == 404
            confirm = await owner.get(url + "/delete")
            _gallery_html(confirm)
            token = {"csrf_token": _csrf(confirm)}
            for data, expected in (({"confirmed": "yes"}, 403), (token, 400)):
                refused = await owner.post(url + "/delete", headers=_browser(confirm), data=data)
                assert refused.status_code == expected
            assert archive_path.is_file()
            if not fail_one:
                with engine.begin() as db:
                    db.execute(
                        export_jobs.update()
                        .where(export_jobs.c.id == job_id)
                        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
                    )
                assert (await owner.get(url + "/download")).status_code == 404
                ExportManager(load_settings(data_dir=tmp_path), engine).cleanup()
                assert not archive_path.exists()
                assert "ZIP expired" in (await owner.get("/exports")).text
                assert "The ZIP has expired" in (await owner.get(url)).text
            removed = await owner.post(
                url + "/delete", headers=_browser(confirm), data={**token, "confirmed": "yes"}
            )
            assert removed.status_code == 303 and removed.headers["location"] == "/exports"
            _gallery_html(await owner.get(url), 404)
            assert "You have no exports yet." in (await owner.get("/exports")).text
            assert not list((tmp_path / "exports").iterdir())

    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_cancel_running_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch)
    server.assets = server.assets[:2]
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    downloads: list[UUID] = []

    async def download(client: ImmichClient, asset_id: UUID, *, edited: bool) -> bytes:
        downloads.append(asset_id)
        task = asyncio.current_task()
        assert task is not None
        task.add_done_callback(lambda _: finished.set())
        entered.set()
        await release.wait()
        return b"synthetic invalid image"

    monkeypatch.setattr(ImmichClient, "download_original", download)

    async def run() -> None:
        async with asyncio.timeout(10), _running(app) as owner, _client(app) as other:
            assert (await _login(owner)).status_code == 303
            assert (await _change(owner, _INITIAL, _CHANGED)).status_code == 303
            assert (await _login(other, "Fixture", _NEXT)).status_code == 303
            owner_run = await _start_review(owner)
            gallery = await owner.get(f"/review?run_id={owner_run}")
            queued = await owner.post(
                "/exports",
                headers=_browser(gallery),
                data={
                    "csrf_token": _csrf(gallery),
                    "run_id": _ids(gallery, "run_id")[0],
                    "profile_id": "default",
                },
            )
            assert queued.status_code == 303
            url = queued.headers["location"]
            await entered.wait()
            page = await owner.get(url)
            assert f'action="{url}/cancel"' in page.text
            assert "Running." in page.text and "<progress " in page.text
            assert f"{url}/delete" not in page.text
            assert (await owner.get(url + "/delete")).status_code == 409
            assert (
                await owner.post(
                    url + "/delete",
                    headers=_browser(page),
                    data={"csrf_token": _csrf(page), "confirmed": "yes"},
                )
            ).status_code == 409
            assert (
                await owner.post(
                    f"/searches/{owner_run}/delete",
                    headers=_browser(gallery),
                    data={"csrf_token": _csrf(gallery), "confirmed": "yes"},
                )
            ).status_code == 303
            assert "Running." in (await owner.get(url)).text
            directory = tmp_path / "exports"
            job_id = UUID(url.rsplit("/", 1)[-1])
            assert (directory / f"{job_id}.part").is_file()
            (directory / f"{job_id}.zip").write_bytes(b"synthetic archive")
            theirs = await other.get("/account/password")
            assert (
                await other.post(
                    url + "/cancel",
                    headers=_browser(theirs),
                    data={"csrf_token": _csrf(theirs)},
                )
            ).status_code == 404
            for invalid_id, status in (("invalid", 422), ("%2e%2e%2fsynthetic", 404)):
                invalid = await owner.post(
                    f"/exports/{invalid_id}/cancel",
                    headers=_browser(page),
                    data={"csrf_token": _csrf(page)},
                )
                assert invalid.status_code == status
            assert (await owner.post(url + "/cancel", headers=_browser(page))).status_code == 403
            assert (directory / f"{job_id}.part").is_file()
            cancelled = await owner.post(
                url + "/cancel", headers=_browser(page), data={"csrf_token": _csrf(page)}
            )
            assert cancelled.status_code == 303
            assert cancelled.headers["location"] == url
            assert not list(directory.iterdir())
            release.set()
            await finished.wait()
            assert len(downloads) == 1
            page = await owner.get(url)
            assert "Cancelled." in page.text and "Cancelled by user" in page.text
            assert "Cancel export" not in page.text
            assert (await owner.get(url + "/download")).status_code == 404
            assert not list(directory.iterdir())

    asyncio.run(run())


def test_lifespan_sweeps_expired_export_but_keeps_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.main._CLEANUP_INTERVAL", 0.01)
    app = _app(tmp_path)
    engine = create_database_engine(tmp_path)
    job_id = UUID(int=20)
    archive = tmp_path / "exports" / f"{job_id}.zip"
    manager = ExportManager(load_settings(data_dir=tmp_path), engine)

    async def run() -> None:
        async with asyncio.timeout(5), _running(app):
            with engine.begin() as db:
                db.execute(
                    export_jobs.insert().values(
                        id=job_id,
                        created_by=1,
                        status="done",
                        settings_snapshot={},
                        output_filename=archive.name,
                        expires_at=datetime.now(UTC) - timedelta(seconds=1),
                    )
                )
                db.execute(
                    export_asset_failures.insert().values(
                        job_id=job_id, asset_id=UUID(int=21), reason="decode_failed"
                    )
                )
                archive.write_bytes(b"synthetic archive")
            while True:
                with engine.connect() as db:
                    if db.scalar(sa.select(export_asset_failures.c.job_id)) is None:
                        break
                await asyncio.sleep(0.01)
            assert not archive.exists()
            job = manager.info(1, job_id)
            assert job is not None and job.expired and not job.available
            assert manager.history(1) == (job,)
            assert manager.open_download(1, job_id) is None

    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_expired_active_export_is_marked_failed(tmp_path: Path) -> None:
    _app(tmp_path)
    engine = create_database_engine(tmp_path)
    manager = ExportManager(load_settings(data_dir=tmp_path), engine)
    job_id = UUID(int=22)
    partial = manager.directory / f"{job_id}.part"
    partial.write_bytes(b"synthetic partial")
    try:
        with engine.begin() as db:
            db.execute(
                export_jobs.insert().values(
                    id=job_id,
                    created_by=1,
                    status="running",
                    settings_snapshot={},
                    expires_at=datetime.now(UTC) - timedelta(seconds=1),
                )
            )
        manager.cleanup()
        job = manager.info(1, job_id)
        assert job is not None and job.status == "failed"
        assert job.failure == "The export expired before it finished."
        assert not partial.exists()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("status", "processed", "failed", "output_bytes", "expected"),
    [
        ("running", 3, 1, 200, 900),
        ("running", 0, 0, 0, None),
        ("running", 2, 2, 0, None),
        ("done", 10, 1, 900, None),
    ],
)
def test_export_size_estimate(
    status: str, processed: int, failed: int, output_bytes: int, expected: int | None
) -> None:
    now = datetime.now(UTC)
    job = ExportInfo(
        id=UUID(int=1),
        status=status,
        total=10,
        processed=processed,
        failed=failed,
        failure=None,
        review_run_id=None,
        source_available=False,
        created_at=now,
        expires_at=now,
        expired=False,
        output_bytes=output_bytes,
        profile_name=None,
    )
    assert job.estimated_bytes == expected


def test_export_restart_cleans_partial_and_marks_interrupted_job(
    tmp_path: Path,
) -> None:
    _app(tmp_path)
    engine = create_database_engine(tmp_path)
    manager = ExportManager(load_settings(data_dir=tmp_path), engine)
    job_id = uuid4()
    partial = manager.directory / f"{job_id}.part"
    partial.write_bytes(b"synthetic partial")
    try:
        with engine.begin() as db:
            db.execute(
                export_jobs.insert().values(
                    id=job_id,
                    created_by=1,
                    status="running",
                    settings_snapshot={},
                    expires_at=datetime.now(UTC) + timedelta(hours=2),
                )
            )
        manager.startup()
        recovered = manager.info(1, job_id)
        assert recovered is not None and recovered.status == "failed"
        assert recovered.failure and "restarted" in recovered.failure
        assert not partial.exists()
    finally:
        engine.dispose()


def test_review_moments_are_deselected_and_can_be_selected_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch)
    server.assets[2]["isFavorite"] = True
    server.assets[1]["isEdited"] = True
    server.assets[0]["width"] = 1000

    async def run() -> None:
        async with _running(app) as user:
            await _login(user)
            await _change(user, _INITIAL, _CHANGED)
            assert (await _search_gallery(user, moment_minutes="2")).status_code == 422
            assert not server.searches
            user_run = await _start_review(user, moment_minutes="5")
            page = await user.get(f"/review?run_id={user_run}")
            assert len(_ids(page)) == 63
            assert "1 of 63 selected" in page.text
            favorite = str(server.assets[2]["id"])
            another = str(server.assets[1]["id"])
            assert _ids(await user.get(f"/review?run_id={user_run}&filter=selected")) == [favorite]
            assert (await _selection(user, page, "save", [favorite, another])).status_code == 303
            assert set(_ids(await user.get(f"/review?run_id={user_run}&filter=selected"))) == {
                favorite,
                another,
            }
            user_run = await _start_review(user, moment_minutes="0")
            assert "63 of 63 selected" in (await user.get(f"/review?run_id={user_run}")).text

    asyncio.run(run())


def test_review_year_and_page_size_navigation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, server = _gallery_app(tmp_path, monkeypatch)
    older = _gallery_asset(80)
    older["localDateTime"] = older["fileCreatedAt"] = "2020-01-01T00:00:00Z"
    server.assets.append(older)

    async def run() -> None:
        async with _running(app) as user:
            await _login(user)
            await _change(user, _INITIAL, _CHANGED)
            user_run = await _start_review(user, start_year="2020")
            page = await user.get(f"/review?run_id={user_run}")
            assert len(_ids(page)) == 64
            assert "2020 (1/1)" in page.text and "2024 (63/63)" in page.text
            assert 'value="120" selected' in page.text
            assert (await user.get(f"/review?run_id={user_run}&year=2021")).status_code == 422
            assert (await user.get(f"/review?run_id={user_run}&per_page=61")).status_code == 422

            invalid = await _selection(user, page, "", goto_year="2021")
            assert invalid.status_code == 422
            invalid_size = await _selection(
                user,
                page,
                "apply_view",
                target_sort="newest",
                target_filter="all",
                target_per_page="61",
            )
            assert invalid_size.status_code == 422
            target = await _selection(user, page, "", _ids(page)[1:], goto_year="2024")
            year = await user.get(target.headers["location"])
            assert year.url.params["year"] == "2024"
            assert "2024 (62/63)" in year.text and len(_ids(year)) == 63
            assert ">Previous year</button>" in year.text

            resized = await _selection(
                user,
                year,
                "apply_view",
                _ids(year)[2:],
                target_sort="oldest",
                target_filter="selected",
                target_per_page="60",
            )
            year_small = await user.get(resized.headers["location"])
            assert year_small.url.params["year"] == "2024"
            assert "2024 (61/63)" in year_small.text and len(_ids(year_small)) == 60
            assert "Page 1 of 2" in year_small.text
            first = _ids(year_small)
            next_page = await _selection(user, year_small, "", first, goto_page="2")
            last = await user.get(next_page.headers["location"])
            assert len(_ids(last)) == 1 and _ids(last)[0] not in first

            other_year = await user.get(
                f"/review?run_id={user_run}&year=2020&filter=selected&per_page=60"
            )
            assert _ids(other_year) == [str(older["id"])]
            assert ">Next year</button>" in other_year.text
            wrong_year = await _selection(
                user, last, "", goto_year="2020", run_id=_ids(last, "run_id")[0]
            )
            older_page = await user.get(wrong_year.headers["location"])
            assert older_page.url.params["year"] == "2020"
            assert "2024 (60/63)" in older_page.text
            stale_page = httpx.Response(
                200, text=last.text, request=httpx.Request("GET", older_page.url)
            )
            assert (await _selection(user, stale_page, "save")).status_code == 409
            all_years = await _selection(user, older_page, "", _ids(older_page), goto_year="all")
            assert "year" not in (await user.get(all_years.headers["location"])).url.params
            year_only = await _selection(user, older_page, "deselect_all")
            scoped = await user.get(year_only.headers["location"])
            assert "2020 (0/1)" in scoped.text and "2024 (60/63)" in scoped.text

    asyncio.run(run())
