"""Authenticated people preferences and same-origin thumbnail proxy."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.engine import Engine

from app.config import Settings
from app.core.auth_web import AuthWeb, read_form
from app.database.schema import MAX_SELECTED_PEOPLE
from app.services.identity import ImmichIdentityError, require_immich_identity
from app.services.immich import ImmichClient, ImmichError, ImmichNotFoundError
from app.services.people import SelectionError, list_people, save_people


def _people_url(include_unnamed: bool) -> str:
    return "/people?include_unnamed=true" if include_unnamed else "/people"


def people_router(web: AuthWeb, settings: Settings, engine: Engine) -> APIRouter:
    router = APIRouter(prefix="/people")

    @router.get("")
    async def show(request: Request, include_unnamed: bool = False) -> Response:
        user_id = web.session(request).account.id
        try:
            async with ImmichClient(settings) as client:
                listing = await list_people(
                    client, engine, user_id, include_unnamed=include_unnamed
                )
        except ImmichIdentityError as exc:
            return await web.account_page(request, "people.html", {"error": str(exc)}, status=503)
        except ImmichError:
            return await web.account_page(
                request, "people.html", {"error": "Could not load people from Immich."}, status=502
            )
        return await web.account_page(
            request,
            "people.html",
            {
                "listing": listing,
                "include_unnamed": include_unnamed,
                "people_url": _people_url(include_unnamed),
            },
        )

    @router.post("")
    async def save(request: Request, include_unnamed: bool = False) -> Response:
        user_id = web.session(request).account.id
        form = await read_form(request)
        values = form.getlist("person_id")

        if len(values) > MAX_SELECTED_PEOPLE:
            raise HTTPException(status_code=422, detail="Choose at most 25 people.")
        try:
            person_ids = tuple(UUID(value if isinstance(value, str) else "") for value in values)
        except ValueError:
            raise HTTPException(status_code=422, detail="Select valid people.") from None
        try:
            async with ImmichClient(settings) as client:
                await save_people(
                    client, engine, user_id, person_ids, include_unnamed=include_unnamed
                )
        except SelectionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ImmichIdentityError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except ImmichError:
            raise HTTPException(status_code=502, detail="Could not save people.") from None
        return RedirectResponse(_people_url(include_unnamed), status_code=303)

    @router.get("/{person_id}/thumbnail")
    async def thumbnail(person_id: UUID) -> Response:
        try:
            async with ImmichClient(settings) as client:
                await require_immich_identity(client, engine)
                image = await client.person_thumbnail(person_id)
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
