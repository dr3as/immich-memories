"""Admin routes protected by both the global guard and an explicit role check."""

import asyncio
from pathlib import Path as FilePath
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from fastapi.responses import RedirectResponse

from app.core.admin import Result, UserManagement
from app.core.auth import PASSWORD_CONFIRM_ERROR, password_policy, username_key
from app.core.auth_web import AuthWeb, form_text, read_form

UserID = Annotated[int, Path(ge=1, le=2**63 - 1)]
_MESSAGES = {
    Result.LAST_ADMIN: "The last administrator cannot be deleted or demoted.",
    Result.DUPLICATE: "That username is already in use.",
    Result.EXPORTS: "Could not remove the user's export files. Check storage access.",
    Result.CHANGED: "The account changed while you were editing it. Try again.",
}
_CHANGE_GUIDANCE = "Choose 12 to 1024 characters, different from the current password and username."


def admin_router(web: AuthWeb, export_directory: FilePath) -> APIRouter:
    management = UserManagement(web.auth, export_directory)

    async def require_admin(request: Request) -> None:
        if not await asyncio.to_thread(management.authorized, web.session(request)):
            raise HTTPException(status_code=403)

    router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

    async def render(request: Request, error: str = "", status: int = 200) -> Response:
        records = await asyncio.to_thread(management.list_users)
        return await web.account_page(
            request, "admin_users.html", {"users": records, "error": error}, status=status
        )

    async def finish(
        request: Request, result: Result, *, redirect: str = "/admin", sign_out: bool = False
    ) -> Response:
        if result is Result.FORBIDDEN:
            raise HTTPException(status_code=403)
        if result is Result.MISSING:
            raise HTTPException(status_code=404)
        if result is Result.OK:
            return (
                web.signed_out(request) if sign_out else RedirectResponse(redirect, status_code=303)
            )
        return await render(request, _MESSAGES[result], 409)

    @router.get("")
    async def list_users(request: Request) -> Response:
        return await render(request)

    @router.post("/users")
    async def create(request: Request) -> Response:
        form = await read_form(request)
        name, role = form_text(form, "username"), form_text(form, "role")
        key = username_key(name)
        if key is None or role not in {"admin", "user"}:
            return await render(request, "Enter a valid username and role.", 400)
        password = form_text(form, "password")
        if password != form_text(form, "confirm_password"):
            return await render(request, PASSWORD_CONFIRM_ERROR, 400)
        if not password_policy(password, name, ""):
            return await render(request, _CHANGE_GUIDANCE, 400)
        encoded = await web.auth.hash(password)
        result = await asyncio.to_thread(
            management.create, web.session(request), name, key, role, encoded
        )
        return await finish(request, result)

    @router.post("/users/{user_id}/role")
    async def change_role(request: Request, user_id: UserID) -> Response:
        role = form_text(await read_form(request), "role")
        if role not in {"admin", "user"}:
            return await render(request, "Choose a valid role.", 400)
        actor = web.session(request)
        result = await asyncio.to_thread(management.change_role, actor, user_id, role)
        return await finish(
            request,
            result,
            redirect="/" if user_id == actor.account.id and role == "user" else "/admin",
        )

    @router.post("/users/{user_id}/password")
    async def reset(request: Request, user_id: UserID) -> Response:
        target = await asyncio.to_thread(management.lookup, user_id)
        if target is None:
            raise HTTPException(status_code=404)
        form = await read_form(request)
        password = form_text(form, "password")
        if password != form_text(form, "confirm_password"):
            return await render(request, PASSWORD_CONFIRM_ERROR, 400)
        if not password_policy(password, target[0], "") or await web.auth.verify(
            target[1], password
        ):
            return await render(request, _CHANGE_GUIDANCE, 400)
        encoded = await web.auth.hash(password)
        actor = web.session(request)
        result = await asyncio.to_thread(management.reset, actor, user_id, target, encoded)
        return await finish(request, result, sign_out=user_id == actor.account.id)

    @router.get("/users/{user_id}/delete")
    async def confirm_delete(request: Request, user_id: UserID) -> Response:
        target = await asyncio.to_thread(management.lookup, user_id)
        if target is None:
            raise HTTPException(status_code=404)
        return await web.account_page(
            request, "admin_delete.html", {"user_id": user_id, "username": target[0]}
        )

    @router.post("/users/{user_id}/delete")
    async def delete(request: Request, user_id: UserID) -> Response:
        if form_text(await read_form(request), "confirmed") != "yes":
            return await render(request, "Confirm deletion before continuing.", 400)
        actor = web.session(request)
        result = await asyncio.to_thread(management.delete, actor, user_id)
        return await finish(request, result, sign_out=user_id == actor.account.id)

    return router
