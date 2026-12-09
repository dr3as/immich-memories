"""Queue exports and serve completed archives to their owners."""

import asyncio
from collections.abc import Iterator
from typing import BinaryIO
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.background import BackgroundTask

from app.core.auth_web import AuthWeb, form_text, read_form
from app.core.people_web import Immich
from app.services.exports import ExportManager, ExportRequestError

FAILURE_TEXT = {
    "download_failed": "Could not be downloaded from Immich.",
    "too_large": "The original file is larger than the download limit.",
    "pixel_limit": "The image has more pixels than the configured limit.",
    "decode_failed": "Could not be read as an image (often HEIC or a damaged file).",
}


class _ExportInput(BaseModel):
    run_id: UUID
    profile_id: int | None = Field(default=None, ge=1, le=2**63 - 1)


def _chunks(stream: BinaryIO) -> Iterator[bytes]:
    with stream:
        while data := stream.read(256 * 1024):
            yield data


def exports_router(web: AuthWeb, manager: ExportManager) -> APIRouter:
    router = APIRouter(prefix="/exports")

    async def error(request: Request, message: str, status: int) -> Response:
        return await web.account_page(request, "export.html", {"error": message}, status=status)

    @router.post("")
    async def create(request: Request, client: Immich) -> Response:
        form = await read_form(request)
        raw_profile = form_text(form, "profile_id")
        try:
            payload = _ExportInput.model_validate(
                {
                    "run_id": form_text(form, "run_id"),
                    "profile_id": None if raw_profile == "default" else raw_profile,
                }
            )
        except ValidationError:
            return await error(request, "The export form is invalid.", 422)
        if client is None:
            return await error(request, "Immich is unavailable.", 502)
        try:
            job_id = await manager.start(
                client, web.session(request).account.id, payload.run_id, payload.profile_id
            )
        except ExportRequestError as exc:
            return await error(request, str(exc), 409)
        return RedirectResponse(f"/exports/{job_id}", status_code=303)

    @router.get("/{job_id}")
    async def show(request: Request, job_id: UUID) -> Response:
        job = await asyncio.to_thread(manager.info, web.session(request).account.id, job_id)
        if job is None:
            return await error(request, "Export not found.", 404)
        return await web.account_page(
            request, "export.html", {"job": job, "failure_text": FAILURE_TEXT}
        )

    @router.post("/{job_id}/cancel")
    async def cancel(request: Request, job_id: UUID) -> Response:
        if not await asyncio.to_thread(manager.cancel, web.session(request).account.id, job_id):
            return await error(request, "Export not found.", 404)
        return RedirectResponse(f"/exports/{job_id}", status_code=303)

    @router.get("/{job_id}/download")
    async def download(request: Request, job_id: UUID) -> Response:
        stream = await asyncio.to_thread(
            manager.open_download, web.session(request).account.id, job_id
        )
        if stream is None:
            return await error(request, "Export not found.", 404)
        return StreamingResponse(
            _chunks(stream),
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="immich-memories.zip"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
            background=BackgroundTask(stream.close),
        )

    return router
