import asyncio
import re
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import anyio.to_thread
import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Mount

from app.config import ConfigError, load_settings
from app.core.auth import LoginThrottle, password_policy
from app.database import create_database_engine
from app.database.schema import sessions, settings, users
from app.main import create_app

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
    csrf = _csrf(await client.get("/login"))
    return await client.post(
        "/login",
        data={"username": username, "password": supplied, "csrf_token": csrf},
        headers={"Origin": str(client.base_url).rstrip("/")},
    )


async def _change(
    client: httpx.AsyncClient, current: str, new: str, username: str = _INITIAL
) -> httpx.Response:
    csrf = _csrf(await client.get("/account/password"))
    return await client.post(
        "/account/password",
        data={"username": username, "current_password": current, "new_password": new},
        headers={"Origin": str(client.base_url).rstrip("/"), "X-CSRF-Token": csrf},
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
            assert _CHANGED not in wrong.text + unknown.text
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
_PRIVATE = {("GET", "/")} | _RESTRICTED
_ORIGIN = "http://127.0.0.1:8080"


def test_route_inventory_and_deny_by_default(tmp_path: Path) -> None:
    app = _app(tmp_path)
    endpoints = {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or ())
    }
    assert endpoints == _PUBLIC | _PRIVATE
    assert [route.path for route in app.routes if isinstance(route, Mount)] == ["/static"]
    assert all(isinstance(route, (APIRoute, Mount)) for route in app.routes)

    # A test-only route exercises the default policy for a later admin router.
    @app.get("/admin/probe")
    async def admin_probe() -> dict[str, bool]:
        return {"allowed": True}

    async def run() -> None:
        async with _running(app) as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/static/auth.css")).status_code == 200
            for method, path in _PRIVATE | {("GET", "/admin/probe")}:
                assert (await client.request(method, path)).status_code == 401
            assert (await _login(client)).status_code == 303
            for method, path in (_PRIVATE - _RESTRICTED) | {("GET", "/admin/probe")}:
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
                assert (await client.get("/admin/probe")).status_code == 403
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
    assert all(limit.allow("127.0.0.1", "fixture") for _ in range(limit.per_pair))
    assert not limit.allow("127.0.0.1", "fixture")
    for attempt in range(limit.global_limit - limit.per_pair):
        assert limit.allow("127.0.0.1", str(attempt))
    assert not limit.allow("127.0.0.2", "other")
    clock += limit.window_seconds
    assert limit.allow("127.0.0.1", "fixture")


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
