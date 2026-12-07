"""Authenticated people preferences and same-origin thumbnail proxy."""

from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.engine import Engine

from app.core.auth_web import AuthWeb, read_form
from app.database.schema import MAX_SELECTED_PEOPLE
from app.services.identity import ImmichIdentityError, require_immich_identity
from app.services.immich import ImmichClient, ImmichError, ImmichNotFoundError
from app.services.people import PeopleListing, SelectionError, list_people, save_people


async def get_immich_client(request: Request) -> ImmichClient | None:
    client: ImmichClient | None = request.app.state.immich_client
    return client


Immich = Annotated[ImmichClient | None, Depends(get_immich_client)]


def _people_url(include_unnamed: bool) -> str:
    return "/people?include_unnamed=true" if include_unnamed else "/people"


def people_router(web: AuthWeb, engine: Engine) -> APIRouter:
    router = APIRouter(prefix="/people")

    async def render(
        request: Request,
        include_unnamed: bool,
        *,
        listing: PeopleListing | None = None,
        error: str = "",
        status: int = 200,
    ) -> Response:
        return await web.account_page(
            request,
            "people.html",
            {
                "listing": listing,
                "error": error,
                "include_unnamed": include_unnamed,
                "people_url": _people_url(include_unnamed),
            },
            status=status,
        )

    @router.get("")
    async def show(request: Request, client: Immich, include_unnamed: bool = False) -> Response:
        user_id = web.session(request).account.id
        if client is None:
            return await render(
                request, include_unnamed, error="Immich is unavailable.", status=502
            )
        try:
            listing = await list_people(client, engine, user_id, include_unnamed=include_unnamed)
        except ImmichIdentityError as exc:
            return await render(request, include_unnamed, error=str(exc), status=503)
        except ImmichError:
            return await render(
                request, include_unnamed, error="Could not load people from Immich.", status=502
            )
        return await render(request, include_unnamed, listing=listing)

    @router.post("")
    async def save(request: Request, client: Immich, include_unnamed: bool = False) -> Response:
        user_id = web.session(request).account.id
        form = await read_form(request)
        values = form.getlist("person_id")
        selected: list[UUID] = []
        invalid = False
        for value in values:
            try:
                selected.append(UUID(value if isinstance(value, str) else ""))
            except ValueError:
                invalid = True

        error = ""
        if len(values) > MAX_SELECTED_PEOPLE:
            error = "Choose at most 25 people."
        elif invalid:
            error = "Select valid people."

        if not error:
            if client is None:
                return await render(
                    request, include_unnamed, error="Immich is unavailable.", status=502
                )
            try:
                await save_people(
                    client, engine, user_id, tuple(selected), include_unnamed=include_unnamed
                )
            except SelectionError as exc:
                error = str(exc)
            except ImmichIdentityError as exc:
                return await render(request, include_unnamed, error=str(exc), status=503)
            except ImmichError:
                return await render(
                    request, include_unnamed, error="Could not save people.", status=502
                )
            else:
                return RedirectResponse(_people_url(include_unnamed), status_code=303)

        listing = None
        if client is not None:
            try:
                listing = await list_people(
                    client, engine, user_id, include_unnamed=include_unnamed
                )
            except (ImmichError, ImmichIdentityError):
                pass
            else:
                offered = {choice.id for choice in listing.choices}
                listing = replace(listing, selected=frozenset(selected) & offered)
        return await render(request, include_unnamed, listing=listing, error=error, status=422)

    @router.get("/{person_id}/thumbnail")
    async def thumbnail(person_id: UUID, client: Immich) -> Response:
        if client is None:
            raise HTTPException(status_code=502, detail="Could not load thumbnail.")
        try:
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
