"""Authenticated search, gallery, selection and scoped asset previews."""

import asyncio
from datetime import datetime
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.engine import Engine

from app.config import Settings
from app.core.auth_web import AuthWeb, form_text, read_form
from app.core.people_web import Immich
from app.services.discovery import (
    DiscoveryQuery,
    DiscoveryRangeError,
    discover_month,
    discovery_stop_message,
)
from app.services.exclusions import exclude_photo, excluded_assets, restore_photo
from app.services.identity import ImmichIdentityError, require_immich_identity
from app.services.immich import ImmichError, ImmichNotFoundError, ThumbnailSize
from app.services.people import saved_person_ids
from app.services.profiles import list_profiles
from app.services.review import (
    PAGE_SIZE,
    ReviewFilter,
    ReviewSort,
    SelectionAction,
    View,
    allows_thumbnail,
    review_page,
    review_preview,
    store_run,
    update_preview_selection,
    update_selection,
)

_MAX_PAGE = (10_000 + PAGE_SIZE - 1) // PAGE_SIZE


class _ViewInput(BaseModel):
    sort: ReviewSort = "newest"
    filter: ReviewFilter = "all"
    page: int = Field(default=1, ge=1, le=_MAX_PAGE)


def _view(request: Request) -> View:
    values = _ViewInput.model_validate(dict(request.query_params))
    return View(values.sort, values.filter, values.page)


def _url(view: View, *, page: int | None = None, asset_id: UUID | None = None) -> str:
    path = f"/review/items/{asset_id}" if asset_id is not None else "/review"
    return (
        path
        + "?"
        + urlencode(
            {
                "sort": view.sort,
                "filter": view.filter,
                "page": page if page is not None else view.page,
            }
        )
    )


class _SelectionInput(BaseModel):
    run_id: UUID
    action: SelectionAction | Literal["apply_view"]
    goto_page: int | None = Field(default=None, ge=1)
    visible: tuple[UUID, ...] = Field(max_length=PAGE_SIZE)
    checked: frozenset[UUID] = Field(max_length=PAGE_SIZE)


class _PreviewSelectionInput(BaseModel):
    run_id: UUID
    action: Literal["select", "deselect"]


def review_router(web: AuthWeb, settings: Settings, engine: Engine) -> APIRouter:
    router = APIRouter()

    def current_month() -> int:
        return datetime.now(settings.tzinfo).month

    async def search_form(
        request: Request,
        count: int,
        *,
        month: str,
        start: str = "",
        end: str = "",
        exclude: bool = True,
        error: str = "",
        status: int = 200,
    ) -> Response:
        return await web.account_page(
            request,
            "search.html",
            {
                "count": count,
                "month": month,
                "start": start,
                "end": end,
                "exclude": exclude,
                "error": error,
            },
            status=status,
        )

    @router.get("/search")
    async def search(request: Request) -> Response:
        ids = await asyncio.to_thread(saved_person_ids, engine, web.session(request).account.id)
        return await search_form(request, len(ids), month=str(current_month()))

    @router.post("/search")
    async def run_search(request: Request, client: Immich) -> Response:
        user_id = web.session(request).account.id
        ids = await asyncio.to_thread(saved_person_ids, engine, user_id)
        form = await read_form(request)
        month = form_text(form, "month") or str(current_month())
        start, end = form_text(form, "start_year"), form_text(form, "end_year")
        exclude = form_text(form, "exclude_current_year") == "yes"

        async def failed(error: str, status: int) -> Response:
            return await search_form(
                request,
                len(ids),
                month=month,
                start=start,
                end=end,
                exclude=exclude,
                error=error,
                status=status,
            )

        if not ids:
            return await failed("Choose at least one person before searching.", 422)
        try:
            query = DiscoveryQuery.model_validate(
                {
                    "user_id": user_id,
                    "month": month,
                    "person_ids": ids,
                    "start_year": start or None,
                    "end_year": end or None,
                    "exclude_current_year": exclude,
                }
            )
        except ValidationError:
            return await failed("Enter a valid month and year range.", 422)
        if client is None:
            return await failed("Immich is unavailable.", 502)
        try:
            result = await discover_month(query, settings, client, engine)
        except DiscoveryRangeError as error:
            return await failed(str(error), 422)
        except ImmichIdentityError as error:
            return await failed(str(error), 503)
        except ImmichError:
            return await failed("Could not search Immich. Try again.", 502)
        await asyncio.to_thread(store_run, engine, query, query.month or current_month(), result)
        return RedirectResponse("/review", status_code=303)

    async def review_error(request: Request, message: str, status: int) -> Response:
        return await web.account_page(
            request, "review_error.html", {"error": message}, status=status
        )

    @router.get("/review")
    async def review(request: Request) -> Response:
        try:
            view = _view(request)
        except ValidationError:
            return await review_error(request, "Choose a valid sort, filter and page.", 422)
        page = await asyncio.to_thread(review_page, engine, web.session(request).account.id, view)
        if page is None:
            return await review_error(request, "Start a search to review photos.", 404)
        if view.page > page.pages:
            return RedirectResponse(_url(view, page=page.pages), status_code=303)
        profiles = await asyncio.to_thread(list_profiles, engine, web.session(request).account.id)
        return await web.account_page(
            request,
            "review.html",
            {
                "page": page,
                "profiles": profiles,
                "view": view,
                "url": _url,
                "limit_message": discovery_stop_message(page.run.stop_reason, page.total),
            },
        )

    @router.get("/review/items/{asset_id}")
    async def preview(request: Request, asset_id: UUID) -> Response:
        try:
            view = _view(request)
        except ValidationError:
            return await review_error(request, "Choose a valid sort, filter and page.", 422)
        result = await asyncio.to_thread(
            review_preview, engine, web.session(request).account.id, asset_id, view
        )
        if result is None:
            return await review_error(request, "This photo is unavailable.", 404)
        run, item, previous, following = result
        return await web.account_page(
            request,
            "review_preview.html",
            {
                "item": item,
                "run_id": run.id,
                "preview_url": _url(view, asset_id=asset_id),
                "back": _url(view),
                "previous": _url(view, asset_id=previous) if previous is not None else None,
                "following": _url(view, asset_id=following) if following is not None else None,
            },
        )

    @router.post("/review/selection")
    async def selection(request: Request) -> Response:
        form = await read_form(request)
        goto = form_text(form, "goto_page")
        try:
            view = _view(request)
            payload = _SelectionInput.model_validate(
                {
                    "run_id": form_text(form, "run_id"),
                    "action": form_text(form, "action") or ("save" if goto else ""),
                    "goto_page": goto or None,
                    "visible": form.getlist("visible_id"),
                    "checked": form.getlist("selected_id"),
                }
            )
            target = view
            action = payload.action
            if action == "apply_view":
                target_input = _ViewInput.model_validate(
                    {
                        "sort": form_text(form, "target_sort"),
                        "filter": form_text(form, "target_filter"),
                    }
                )
                target = View(target_input.sort, target_input.filter, target_input.page)
                action = "save"
            elif action == "save" and payload.goto_page is not None:
                target = View(view.sort, view.filter, min(payload.goto_page, _MAX_PAGE))
        except ValidationError:
            return await review_error(request, "The selection form is invalid.", 422)
        status = await asyncio.to_thread(
            update_selection,
            engine,
            web.session(request).account.id,
            payload.run_id,
            view,
            action,
            payload.visible,
            payload.checked,
        )
        if status == "missing":
            return await review_error(request, "This review run is unavailable.", 404)
        if status == "stale":
            return await review_error(request, "The page changed. Reload before saving.", 409)
        return RedirectResponse(_url(target), status_code=303)

    @router.post("/review/items/{asset_id}")
    async def preview_selection(request: Request, asset_id: UUID) -> Response:
        form = await read_form(request)
        try:
            view = _view(request)
            payload = _PreviewSelectionInput.model_validate(
                {"run_id": form_text(form, "run_id"), "action": form_text(form, "action")}
            )
        except ValidationError:
            return await review_error(request, "The selection form is invalid.", 422)
        saved = await asyncio.to_thread(
            update_preview_selection,
            engine,
            web.session(request).account.id,
            payload.run_id,
            asset_id,
            payload.action == "select",
        )
        if not saved:
            return await review_error(request, "This photo is unavailable.", 404)
        return RedirectResponse(_url(view, asset_id=asset_id), status_code=303)

    @router.post("/review/items/{asset_id}/exclude")
    async def exclude(request: Request, asset_id: UUID) -> Response:
        try:
            run_id = UUID(form_text(await read_form(request), "run_id"))
        except ValueError:
            return await review_error(request, "The exclusion form is invalid.", 422)
        if not await asyncio.to_thread(
            exclude_photo, engine, web.session(request).account.id, run_id, asset_id
        ):
            return await review_error(request, "This photo is unavailable.", 404)
        return RedirectResponse("/review", status_code=303)

    @router.get("/exclusions")
    async def list_exclusions(request: Request) -> Response:
        assets = await asyncio.to_thread(excluded_assets, engine, web.session(request).account.id)
        return await web.account_page(request, "exclusions.html", {"assets": assets})

    @router.post("/exclusions/{asset_id}/restore")
    async def restore(request: Request, asset_id: UUID) -> Response:
        if not await asyncio.to_thread(
            restore_photo, engine, web.session(request).account.id, asset_id
        ):
            return await review_error(request, "This exclusion is unavailable.", 404)
        return RedirectResponse("/exclusions", status_code=303)

    @router.get("/review/items/{asset_id}/thumbnail")
    async def thumbnail(
        request: Request,
        asset_id: UUID,
        client: Immich,
        size: ThumbnailSize = "thumbnail",
    ) -> Response:
        if not await asyncio.to_thread(
            allows_thumbnail, engine, web.session(request).account.id, asset_id
        ):
            raise HTTPException(status_code=404)
        if client is None:
            raise HTTPException(status_code=502, detail="Could not load thumbnail.")
        try:
            await require_immich_identity(client, engine)
            image = await client.asset_thumbnail(asset_id, size=size)
        except ImmichNotFoundError:
            raise HTTPException(status_code=404) from None
        except (ImmichError, ImmichIdentityError):
            raise HTTPException(status_code=502, detail="Could not load thumbnail.") from None
        return Response(
            image.content,
            media_type=image.content_type,
            headers={
                "Cache-Control": "private, max-age=300",
                "Vary": "Cookie",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
