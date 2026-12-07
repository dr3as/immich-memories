import asyncio
import re
import socket
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import anyio.to_thread
import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute, Mount

from app import reset_admin
from app.config import ConfigError, load_settings
from app.core.admin import Result, UserManagement
from app.core.auth import Auth, LoginThrottle, hash_password, password_policy
from app.database import create_database_engine
from app.database.schema import exclusions, export_jobs, export_profiles, sessions, settings, users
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
        data={"username": username, "current_password": current, "new_password": new},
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

    admin_paths = {(method, path.replace("{user_id}", "1")) for method, path in _ADMIN}

    # A test-only route exercises the default policy for a later admin router.
    @app.get("/admin/probe")
    async def admin_probe() -> dict[str, bool]:
        return {"allowed": True}

    async def run() -> None:
        async with _running(app) as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/static/auth.css")).status_code == 200
            for method, path in _PRIVATE | admin_paths | {("GET", "/admin/probe")}:
                assert (await client.request(method, path)).status_code == 401
            assert (await _login(client)).status_code == 303
            for method, path in (_PRIVATE - _RESTRICTED) | admin_paths | {("GET", "/admin/probe")}:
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
            created = await _admin_post(
                admin, page, "/admin/users", username="Member", role="user", password=_NEXT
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
            reset = await _admin_post(admin, page, path + "/password", password=_NEXT)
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
            blocked = await _admin_post(admin, confirm, path + "/delete", confirmed="yes")
            assert blocked.status_code == 409 and "owns export jobs" in blocked.text
            assert (await second.get("/")).status_code == 200
            with engine.begin() as db:
                db.execute(export_jobs.delete().where(export_jobs.c.id == job_id))
            deleted = await _admin_post(admin, confirm, path + "/delete", confirmed="yes")
            assert deleted.status_code == 303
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
                client, page, "/admin/users", username="Replacement", role="admin", password=_NEXT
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
