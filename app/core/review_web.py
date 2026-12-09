"""Authenticated search, gallery, selection and scoped asset previews."""

import asyncio
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Literal, Self
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from sqlalchemy.engine import Engine

from app.config import Settings
from app.core.auth_web import AuthWeb, form_text, read_form
from app.core.people_web import Immich
from app.services.discovery import (
    MOMENT_CHOICES,
    DiscoveryQuery,
    DiscoveryRangeError,
    discover_month,
    discovery_stop_message,
)
from app.services.exclusions import exclude_photo, excluded_assets, restore_photo
from app.services.exports import allows_failure_preview
from app.services.identity import ImmichIdentityError, require_immich_identity
from app.services.immich import ImmichError, ImmichNotFoundError, ThumbnailSize
from app.services.people import saved_person_ids
from app.services.profiles import list_profiles
from app.services.review import (
    DEFAULT_PAGE_SIZE,
    MAX_SEARCH_NAME,
    PAGE_SIZES,
    PageSize,
    ReviewFilter,
    ReviewSort,
    ReviewYearError,
    SavedSearchLimitError,
    SelectionAction,
    View,
    allows_thumbnail,
    delete_run,
    get_run,
    list_runs,
    refresh_query,
    refresh_run,
    rename_run,
    review_page,
    review_preview,
    store_run,
    update_preview_selection,
    update_selection,
)

_YEAR_ERROR = "Choose a year in this review run."


def _max_page(size: PageSize) -> int:
    return (10_000 + size - 1) // size


class _ViewInput(BaseModel):
    sort: ReviewSort = "newest"
    filter: ReviewFilter = "all"
    page: int = Field(default=1, ge=1)
    per_page: PageSize = DEFAULT_PAGE_SIZE
    year: int | None = Field(default=None, ge=1900, le=9999)

    @field_validator("per_page", mode="before")
    @classmethod
    def parse_per_page(cls, value: object) -> object:
        for size in PAGE_SIZES:
            if value == str(size):
                return size
        return value

    @model_validator(mode="after")
    def validate_page(self) -> Self:
        if self.page > _max_page(self.per_page):
            raise ValueError("Page exceeds the review limit.")
        return self


def _view(request: Request) -> View:
    values = _ViewInput.model_validate(dict(request.query_params))
    return View(values.sort, values.filter, values.page, values.per_page, values.year)


def _url(run_id: UUID, view: View, *, asset_id: UUID | None = None, selection: bool = False) -> str:
    path = "/review/selection" if selection else "/review"
    if asset_id is not None:
        path = f"/review/items/{asset_id}"
    params = {
        "run_id": str(run_id),
        "sort": view.sort,
        "filter": view.filter,
        "page": view.page,
        "per_page": view.per_page,
    }
    if view.year is not None:
        params["year"] = view.year
    return path + "?" + urlencode(params)


class _SelectionInput(BaseModel):
    run_id: UUID
    action: SelectionAction | Literal["apply_view"]
    goto_page: int | None = Field(default=None, ge=1)
    goto_year: int | Literal["all"] | None = None
    per_page: PageSize
    visible: tuple[UUID, ...]
    checked: tuple[UUID, ...]

    @model_validator(mode="after")
    def validate_page_size(self) -> Self:
        if max(len(self.visible), len(self.checked)) > self.per_page:
            raise ValueError("Selection exceeds the page size.")
        return self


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
        moments: str = "5",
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
                "moments": moments,
                "moment_choices": MOMENT_CHOICES,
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
        moments = form_text(form, "moment_minutes") if "moment_minutes" in form else "5"

        async def failed(error: str, status: int) -> Response:
            return await search_form(
                request,
                len(ids),
                month=month,
                start=start,
                end=end,
                exclude=exclude,
                moments=moments,
                error=error,
                status=status,
            )

        if moments not in MOMENT_CHOICES:
            return await failed("Choose a valid moment interval.", 422)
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
                    "moment_minutes": int(moments),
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
        try:
            run_id = await asyncio.to_thread(
                store_run, engine, query, query.month or current_month(), result
            )
        except SavedSearchLimitError as error:
            return await failed(str(error), 409)
        return RedirectResponse(f"/review?run_id={run_id}", status_code=303)

    async def review_error(request: Request, message: str, status: int) -> Response:
        return await web.account_page(
            request, "review_error.html", {"error": message}, status=status
        )

    @router.get("/searches")
    async def searches(request: Request) -> Response:
        runs = await asyncio.to_thread(list_runs, engine, web.session(request).account.id)
        return await web.account_page(request, "searches.html", {"runs": runs})

    @router.post("/searches/{run_id}/rename")
    async def rename(request: Request, run_id: UUID) -> Response:
        name = form_text(await read_form(request), "name").strip()
        if len(name) > MAX_SEARCH_NAME:
            return await review_error(request, f"Use {MAX_SEARCH_NAME} characters or fewer.", 422)
        if not await asyncio.to_thread(
            rename_run, engine, web.session(request).account.id, run_id, name or None
        ):
            return await review_error(request, "Saved search not found.", 404)
        return RedirectResponse(f"/review?run_id={run_id}", status_code=303)

    @router.get("/searches/{run_id}/delete")
    async def confirm_delete(request: Request, run_id: UUID) -> Response:
        run = await asyncio.to_thread(get_run, engine, web.session(request).account.id, run_id)
        if run is None:
            return await review_error(request, "Saved search not found.", 404)
        return await web.account_page(request, "search_delete.html", {"run": run})

    @router.post("/searches/{run_id}/delete")
    async def delete(request: Request, run_id: UUID) -> Response:
        if form_text(await read_form(request), "confirmed") != "yes":
            return await review_error(request, "Confirm deletion before continuing.", 400)
        if not await asyncio.to_thread(delete_run, engine, web.session(request).account.id, run_id):
            return await review_error(request, "Saved search not found.", 404)
        return RedirectResponse("/searches", status_code=303)

    @router.post("/searches/{run_id}/refresh")
    async def refresh(request: Request, run_id: UUID, client: Immich) -> Response:
        user_id = web.session(request).account.id
        saved = await asyncio.to_thread(refresh_query, engine, user_id, run_id)
        if saved is None:
            return await review_error(request, "Saved search not found.", 404)
        query, assets = saved
        if client is None:
            return await review_error(request, "Immich is unavailable.", 502)
        try:
            result = await discover_month(query, settings, client, engine, preferred_assets=assets)
        except DiscoveryRangeError as error:
            return await review_error(request, str(error), 422)
        except ImmichIdentityError as error:
            return await review_error(request, str(error), 503)
        except ImmichError:
            return await review_error(request, "Could not search Immich. Try again.", 502)
        if result.truncated:
            return await review_error(
                request, "Refresh reached a search limit. The saved search is unchanged.", 409
            )
        counts = await asyncio.to_thread(refresh_run, engine, query, run_id, result)
        if counts is None:
            return await review_error(request, "Saved search not found.", 404)
        return RedirectResponse(
            f"/review?run_id={run_id}&added={counts.added}&removed={counts.removed}",
            status_code=303,
        )

    @router.get("/review")
    async def review(
        request: Request,
        run_id: UUID | None = None,
        added: Annotated[int | None, Query(ge=0, le=10_000)] = None,
        removed: Annotated[int | None, Query(ge=0, le=10_000)] = None,
    ) -> Response:
        if run_id is None:
            return RedirectResponse("/searches", status_code=303)
        try:
            view = _view(request)
        except ValidationError:
            return await review_error(
                request, "Choose a valid sort, filter, page size, page and year.", 422
            )
        try:
            page = await asyncio.to_thread(
                review_page, engine, web.session(request).account.id, run_id, view
            )
        except ReviewYearError:
            return await review_error(request, _YEAR_ERROR, 422)
        if page is None:
            return await review_error(request, "Start a search to review photos.", 404)
        if view.page > page.pages:
            return RedirectResponse(_url(run_id, replace(view, page=page.pages)), status_code=303)
        profiles = await asyncio.to_thread(list_profiles, engine, web.session(request).account.id)
        years = [entry.year for entry in page.years]
        previous_year = next(
            (year for year in reversed(years) if view.year is not None and year < view.year), None
        )
        next_year = next(
            (year for year in years if view.year is not None and year > view.year), None
        )
        return await web.account_page(
            request,
            "review.html",
            {
                "page": page,
                "profiles": profiles,
                "view": view,
                "url": lambda view, **options: _url(run_id, view, **options),
                "max_search_name": MAX_SEARCH_NAME,
                "refresh_summary": f"{added} new, {removed} removed"
                if added is not None and removed is not None
                else None,
                "page_sizes": PAGE_SIZES,
                "previous_year": previous_year,
                "next_year": next_year,
                "limit_message": discovery_stop_message(page.run.stop_reason, page.total),
            },
        )

    @router.get("/review/items/{asset_id}")
    async def preview(
        request: Request, asset_id: UUID, run_id: UUID | None = None, export_id: UUID | None = None
    ) -> Response:
        try:
            view = _view(request)
        except ValidationError:
            return await review_error(
                request, "Choose a valid sort, filter, page size, page and year.", 422
            )
        user_id = web.session(request).account.id
        result = None
        if run_id is not None:
            try:
                result = await asyncio.to_thread(
                    review_preview, engine, user_id, run_id, asset_id, view
                )
            except ReviewYearError:
                return await review_error(request, _YEAR_ERROR, 422)
        if result is None or run_id is None:
            if export_id is not None and await asyncio.to_thread(
                allows_failure_preview, engine, user_id, export_id, asset_id
            ):
                return await web.account_page(
                    request, "review_preview.html", {"asset_id": asset_id, "export_id": export_id}
                )
            return await review_error(request, "This photo is unavailable.", 404)
        run, item, previous, following = result
        return await web.account_page(
            request,
            "review_preview.html",
            {
                "item": item,
                "run_id": run.id,
                "preview_url": _url(run_id, view, asset_id=asset_id),
                "back": _url(run_id, view),
                "previous": _url(run_id, view, asset_id=previous) if previous is not None else None,
                "following": _url(run_id, view, asset_id=following)
                if following is not None
                else None,
            },
        )

    @router.post("/review/selection")
    async def selection(request: Request) -> Response:
        form = await read_form(request)
        goto = form_text(form, "goto_page")
        goto_year = form_text(form, "goto_year")
        try:
            view = _view(request)
            payload = _SelectionInput.model_validate(
                {
                    "run_id": form_text(form, "run_id"),
                    "action": form_text(form, "action") or ("save" if goto or goto_year else ""),
                    "goto_page": goto or None,
                    "goto_year": goto_year or None,
                    "per_page": view.per_page,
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
                        "per_page": form_text(form, "target_per_page")
                        if "target_per_page" in form
                        else view.per_page,
                    }
                )
                target = View(
                    target_input.sort, target_input.filter, 1, target_input.per_page, view.year
                )
                action = "save"
            elif action == "save" and payload.goto_page is not None:
                target = replace(view, page=min(payload.goto_page, _max_page(view.per_page)))
            elif action == "save" and payload.goto_year is not None:
                target = replace(
                    view, page=1, year=None if payload.goto_year == "all" else payload.goto_year
                )
        except ValidationError:
            return await review_error(request, "The selection form is invalid.", 422)
        try:
            status = await asyncio.to_thread(
                update_selection,
                engine,
                web.session(request).account.id,
                payload.run_id,
                view,
                action,
                payload.visible,
                frozenset(payload.checked),
                target.year,
            )
        except ReviewYearError:
            return await review_error(request, _YEAR_ERROR, 422)
        if status == "missing":
            return await review_error(request, "This review run is unavailable.", 404)
        if status == "stale":
            return await review_error(request, "The page changed. Reload before saving.", 409)
        return RedirectResponse(_url(payload.run_id, target), status_code=303)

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
        try:
            saved = await asyncio.to_thread(
                update_preview_selection,
                engine,
                web.session(request).account.id,
                payload.run_id,
                asset_id,
                payload.action == "select",
                view.year,
            )
        except ReviewYearError:
            return await review_error(request, _YEAR_ERROR, 422)
        if not saved:
            return await review_error(request, "This photo is unavailable.", 404)
        return RedirectResponse(_url(payload.run_id, view, asset_id=asset_id), status_code=303)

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
        return RedirectResponse(f"/review?run_id={run_id}", status_code=303)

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
        run_id: UUID | None = None,
        export_id: UUID | None = None,
    ) -> Response:
        user_id = web.session(request).account.id
        if export_id is None:
            allowed = await asyncio.to_thread(allows_thumbnail, engine, user_id, asset_id, run_id)
        else:
            allowed = await asyncio.to_thread(
                allows_failure_preview, engine, user_id, export_id, asset_id
            )
        if not allowed:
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
