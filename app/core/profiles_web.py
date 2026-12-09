"""HTML forms for per-user export profiles and metadata choices."""

import asyncio

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.core.auth_web import AuthWeb, form_text, read_form
from app.services.imaging import MetadataChoices
from app.services.profiles import (
    DEFAULT_PROFILE,
    Profile,
    delete_profile,
    list_profiles,
    load_metadata,
    save_metadata,
    save_profile,
)

_PRESETS = {
    "2560x1440": (2560, 1440),
    "1920x1080": (1920, 1080),
    "1280x800": (1280, 800),
    "1024x600": (1024, 600),
    "800x480": (800, 480),
}


def profiles_router(web: AuthWeb, engine: Engine) -> APIRouter:
    router = APIRouter()

    async def render(request: Request, error: str = "", status: int = 200) -> Response:
        profiles = await asyncio.to_thread(list_profiles, engine, web.session(request).account.id)
        return await web.account_page(
            request,
            "profiles.html",
            {"profiles": profiles, "default": DEFAULT_PROFILE, "presets": _PRESETS, "error": error},
            status=status,
        )

    @router.get("/profiles")
    async def profiles(request: Request) -> Response:
        return await render(request)

    async def save(request: Request, profile_id: int | None) -> Response:
        user_id = web.session(request).account.id
        form = await read_form(request)
        preset = form_text(form, "resolution")
        width: object = form_text(form, "width") or None
        height: object = form_text(form, "height") or None
        if preset == "original":
            width = height = None
        elif preset in _PRESETS:
            width, height = _PRESETS[preset]
        elif preset != "custom" or width is None or height is None:
            return await render(request, "Choose a resolution or enter both dimensions.", 422)
        resize = form_text(form, "resize_mode")
        try:
            profile = Profile.model_validate(
                {
                    "name": form_text(form, "name"),
                    "width": width,
                    "height": height,
                    "jpeg_quality": form_text(form, "jpeg_quality"),
                    "resize_mode": "blur_fill" if resize == "blur" else resize,
                    "background_color": form_text(form, "background_color"),
                    "max_photos": form_text(form, "max_photos") or None,
                    "randomize_order": form_text(form, "randomize_order") == "yes",
                    "prefer_edited": form_text(form, "prefer_edited") == "yes",
                }
            )
        except ValidationError:
            return await render(request, "Enter valid profile settings.", 422)
        try:
            saved = await asyncio.to_thread(save_profile, engine, user_id, profile_id, profile)
        except IntegrityError:
            return await render(request, "Choose a unique profile name.", 409)
        if not saved:
            return await render(request, "Profile not found.", 404)
        return RedirectResponse("/profiles", status_code=303)

    @router.post("/profiles")
    async def create(request: Request) -> Response:
        return await save(request, None)

    @router.post("/profiles/{profile_id}")
    async def edit(request: Request, profile_id: int) -> Response:
        return await save(request, profile_id)

    @router.post("/profiles/{profile_id}/delete")
    async def remove(request: Request, profile_id: int) -> Response:
        if not await asyncio.to_thread(
            delete_profile, engine, web.session(request).account.id, profile_id
        ):
            return await render(request, "Profile not found.", 404)
        return RedirectResponse("/profiles", status_code=303)

    @router.get("/settings")
    async def preferences(request: Request) -> Response:
        choices = await asyncio.to_thread(load_metadata, engine, web.session(request).account.id)
        return await web.account_page(request, "settings.html", {"choices": choices})

    @router.post("/settings")
    async def save_preferences(request: Request) -> Response:
        form = await read_form(request)
        choices = MetadataChoices(
            **{
                key: form_text(form, key) == "yes"
                for key in ("keep_capture_datetime", "keep_camera", "keep_gps")
            }
        )
        await asyncio.to_thread(save_metadata, engine, web.session(request).account.id, choices)
        return RedirectResponse("/settings", status_code=303)

    return router
