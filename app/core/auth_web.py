"""Central browser authentication and CSRF policy."""

from __future__ import annotations

import asyncio
import hmac
import logging
from pathlib import Path
from secrets import token_bytes, token_urlsafe
from time import time
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.datastructures import FormData

from app.core.auth import PASSWORD_MAX, Auth, Session, password_policy, username_key, valid_token
from app.database.schema import normalize_username

_APP = Path(__file__).parents[1]
_PUBLIC = {("GET", "/healthz"), ("GET", "/login"), ("POST", "/login")}
_RESTRICTED = {("GET", "/account/password"), ("POST", "/account/password"), ("POST", "/logout")}
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
_LOGIN_TTL = 600
_logger = logging.getLogger("uvicorn.error").getChild("authentication")


class CSRFRejectedError(Exception):
    """Forbidden request without public diagnostic details."""


async def _csrf_error(request: Request, exc: Exception) -> Response:
    return Response(status_code=403)


def _cookie_name(request: Request, kind: str) -> str:
    prefix = "__Host-" if request.url.scheme == "https" else ""
    return prefix + "immich_" + kind


def _cookie(
    response: Response, request: Request, kind: str, value: str, *, max_age: int | None = None
) -> None:
    response.set_cookie(
        _cookie_name(request, kind),
        value,
        max_age=max_age,
        path="/",
        secure=request.url.scheme == "https",
        httponly=True,
        samesite="strict",
    )


def _origin(value: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
        ):
            return None
        default_port = 443 if parsed.scheme == "https" else 80
        return (
            parsed.scheme,
            parsed.hostname,
            parsed.port if parsed.port is not None else default_port,
        )
    except ValueError:
        return None


def _same_origin(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        return False
    sources = request.headers.getlist("origin") or request.headers.getlist("referer")
    if len(sources) != 1:
        return False
    expected = _origin(str(request.url))
    return expected is not None and _origin(sources[0]) == expected


async def read_form(request: Request) -> FormData:
    length = request.headers.get("content-length", "")
    if not length.isascii() or not length.isdecimal() or len(length) > 5 or int(length) > 65536:
        raise CSRFRejectedError
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/x-www-form-urlencoded":
        raise CSRFRejectedError
    try:
        return await request.form()
    except Exception:
        raise CSRFRejectedError from None


def form_text(form: FormData, name: str) -> str:
    values = form.getlist(name)
    if len(values) == 1 and isinstance(values[0], str):
        return values[0]
    return ""


def _restricted_redirect(request: Request, target: str, otherwise: int) -> HTTPException:
    if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        return HTTPException(status_code=303, headers={"Location": target})
    return HTTPException(status_code=otherwise)


class AuthWeb:
    def __init__(self, auth: Auth) -> None:
        self.auth = auth
        self._login_signing_key = token_bytes(32)
        self._proxy_warning_logged = False
        self._templates = Jinja2Templates(
            env=Environment(
                loader=FileSystemLoader(_APP / "templates"),
                autoescape=select_autoescape(("html",)),
            )
        )

    def _login_signature(self, payload: str) -> str:
        return hmac.digest(self._login_signing_key, payload.encode("ascii"), "sha256").hex()

    def _login_csrf(self, token: str) -> bool:
        if not token.isascii() or len(token) > 128:
            return False
        nonce, sep, remainder = token.partition(".")
        expiry, _, signature = remainder.partition(".")
        if not sep or len(nonce) != 43 or not expiry.isdecimal() or len(expiry) > 12:
            return False
        return int(expiry) >= time() and hmac.compare_digest(
            signature, self._login_signature(nonce + "." + expiry)
        )

    async def guard(self, request: Request) -> None:
        """Apply default authentication and CSRF to every API route."""
        route = (request.method, request.url.path)
        if route in _PUBLIC:
            if route == ("POST", "/login"):
                await self._require_csrf(
                    request, request.cookies.get(_cookie_name(request, "login")), login=True
                )
            return

        token = request.cookies.get(_cookie_name(request, "session"))
        session = (
            await asyncio.to_thread(self.auth.session, token)
            if token is not None and valid_token(token)
            else None
        )
        if session is None:
            raise _restricted_redirect(request, "/login", 401)
        if session.restricted and route not in _RESTRICTED:
            raise _restricted_redirect(request, "/account/password", 403)
        if (
            route[1] == "/admin" or route[1].startswith("/admin/")
        ) and session.account.role != "admin":
            raise HTTPException(status_code=403)
        if request.method in _UNSAFE:
            await self._require_csrf(request, session.csrf_token)
        request.state.auth_session = session

    async def _require_csrf(
        self, request: Request, expected: str | None, *, login: bool = False
    ) -> None:
        origin = _origin(request.headers.get("origin", ""))
        if (
            not self._proxy_warning_logged
            and request.url.scheme == "http"
            and origin is not None
            and origin[0] == "https"
        ):
            self._proxy_warning_logged = True
            _logger.warning(
                "HTTPS Origin received over HTTP. Check IMMICH_MEMORIES_TRUSTED_PROXIES."
            )
        if expected is None or not _same_origin(request):
            raise CSRFRejectedError
        sources = request.headers.getlist("x-csrf-token")
        if len(sources) > 1:
            raise CSRFRejectedError
        presented = sources[0] if sources else form_text(await read_form(request), "csrf_token")
        if len(presented) > 128 or not presented.isascii() or not expected.isascii():
            raise CSRFRejectedError
        if not hmac.compare_digest(expected, presented) or (
            login and not self._login_csrf(expected)
        ):
            raise CSRFRejectedError

    async def _login_page(self, request: Request, error: str = "", status: int = 200) -> Response:
        loopback = request.client is not None and request.client.host in {"127.0.0.1", "::1"}
        payload = f"{token_urlsafe(32)}.{int(time()) + _LOGIN_TTL}"
        csrf = payload + "." + self._login_signature(payload)
        response = self._templates.TemplateResponse(
            request,
            "login.html",
            {
                "csrf_token": csrf,
                "error": error,
                "default_admin_warning": loopback and await self.auth.default_admin_warning(),
            },
            status_code=status,
        )
        _cookie(response, request, "login", csrf, max_age=_LOGIN_TTL)
        return response

    async def login_page(self, request: Request) -> Response:
        return await self._login_page(request)

    async def login(self, request: Request) -> Response:
        form = await read_form(request)
        key = username_key(form_text(form, "username")) or ""
        password = form_text(form, "password")
        client = request.client.host if request.client else ""
        window = self.auth.throttle.allow(client, key)
        if window is None:
            return await self._login_page(request, "Too many attempts. Try again shortly.", 429)
        result = None
        if 0 < len(password) <= PASSWORD_MAX:
            result = await self.auth.login(
                key, password, request.cookies.get(_cookie_name(request, "session"))
            )
        if result is None:
            return await self._login_page(request, "Invalid username or password.", 401)
        self.auth.throttle.verified(client, key, window)
        token, restricted = result
        response = RedirectResponse("/account/password" if restricted else "/", status_code=303)
        _cookie(response, request, "session", token)
        _cookie(response, request, "login", "", max_age=0)
        return response

    @staticmethod
    def session(request: Request) -> Session:
        session: Session = request.state.auth_session
        return session

    async def account_page(
        self, request: Request, template: str, values: dict[str, object], *, status: int = 200
    ) -> Response:
        session = self.session(request)
        is_admin = session.account.role == "admin"
        return self._templates.TemplateResponse(
            request,
            template,
            {
                **values,
                "csrf_token": session.csrf_token,
                "is_admin": is_admin,
                "authenticated": True,
                "default_admin_warning": is_admin and await self.auth.default_admin_warning(),
            },
            status_code=status,
        )

    async def home(self, request: Request) -> Response:
        return await self.account_page(
            request, "home.html", {"username": self.session(request).account.username}
        )

    async def _password_page(
        self, request: Request, error: str = "", status: int = 200
    ) -> Response:
        session = self.session(request)
        return await self.account_page(
            request,
            "password.html",
            {
                "username": session.account.username,
                "restricted": session.restricted,
                "error": error,
            },
            status=status,
        )

    async def password_page(self, request: Request) -> Response:
        return await self._password_page(request)

    async def change_account(self, request: Request) -> Response:
        session = self.session(request)
        account = session.account
        form = await read_form(request)
        username = form_text(form, "username")
        key = username_key(username)
        current = form_text(form, "current_password")
        new = form_text(form, "new_password")
        if key is None:
            return await self._password_page(request, "Enter a valid username.", 400)
        if (session.restricted or new) and not password_policy(new, username, current):
            return await self._password_page(
                request,
                "Choose a different password of 12 to 1024 characters. "
                "Avoid the default password and your username.",
                400,
            )
        if new and normalize_username(new) == normalize_username(account.username):
            return await self._password_page(
                request, "Choose a password different from your username.", 400
            )
        client = request.client.host if request.client else ""
        account_key = normalize_username(account.username)
        window = self.auth.throttle.allow(client, account_key)
        if window is None:
            return await self._password_page(request, "Too many attempts. Try again shortly.", 429)
        if not 0 < len(current) <= PASSWORD_MAX or not await self.auth.verify(
            account.password_hash, current
        ):
            return await self._password_page(request, "The current password is incorrect.", 403)
        self.auth.throttle.verified(client, account_key, window)
        if not new and normalize_username(current) == key:
            return await self._password_page(
                request, "Choose a username different from your password.", 400
            )
        password_hash = await self.auth.hash(new) if new else None
        token = await asyncio.to_thread(
            self.auth.update_account, session, username, key, password_hash
        )
        if token is None:
            return await self._password_page(
                request, "Could not save the account. Check the username and sign in again.", 409
            )
        response = RedirectResponse("/", status_code=303)
        _cookie(response, request, "session", token)
        return response

    async def logout(self, request: Request) -> Response:
        await asyncio.to_thread(self.auth.logout, self.session(request))
        return self.signed_out(request)

    @staticmethod
    def signed_out(request: Request) -> Response:
        response = RedirectResponse("/login", status_code=303)
        _cookie(response, request, "session", "", max_age=0)
        return response

    def install(self, app: FastAPI) -> None:
        app.add_exception_handler(CSRFRejectedError, _csrf_error)
        app.add_api_route("/login", self.login_page, methods=["GET"])
        app.add_api_route("/login", self.login, methods=["POST"])
        app.add_api_route("/", self.home, methods=["GET"])
        app.add_api_route("/account/password", self.password_page, methods=["GET"])
        app.add_api_route("/account/password", self.change_account, methods=["POST"])
        app.add_api_route("/logout", self.logout, methods=["POST"])
        app.mount("/static", StaticFiles(directory=_APP / "static"), name="static")
