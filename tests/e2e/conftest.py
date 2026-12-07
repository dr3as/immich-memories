"""Run the real application and a synthetic Immich server on loopback."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from socket import AF_INET, SOCK_STREAM, socket
from struct import pack
from threading import Thread
from time import monotonic, sleep
from typing import TYPE_CHECKING, Literal
from uuid import UUID
from zlib import compress, crc32

import pytest
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import SecretStr
from uvicorn import Config, Server

from app.config import Settings
from app.main import create_app
from app.services.connection import ConnectionReport

if TYPE_CHECKING:
    from playwright.sync_api import Page

_PEOPLE = (
    {"id": str(UUID(int=1, version=4)), "name": "Person A", "isHidden": False},
    {"id": str(UUID(int=2, version=4)), "name": "Person <C>", "isHidden": False},
)
_ACCOUNT = str(UUID(int=3, version=4))
_PERMISSIONS = ["user.read", "person.read", "asset.read", "asset.view", "asset.download"]


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", compress(b"\x00\x20\x60\xa0"))
        + chunk(b"IEND", b"")
    )


def _fake_immich() -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    png = _png()
    people_ids = {person["id"] for person in _PEOPLE}
    captures = sorted(
        (
            (datetime(2020 + i % 5, 12, 1 + i // 5, 12, tzinfo=UTC), UUID(int=1000 + i, version=4))
            for i in range(130)
        ),
        reverse=True,
    )
    assets = {
        asset_id: {
            "id": str(asset_id),
            "ownerId": _ACCOUNT,
            "type": "IMAGE",
            "visibility": "timeline",
            "isTrashed": False,
            "localDateTime": capture.isoformat(),
            "fileCreatedAt": capture.isoformat(),
            "checksum": "synthetic-checksum",
            "isEdited": False,
            "width": 1,
            "height": 1,
            "duration": None,
            "thumbhash": None,
            "people": _PEOPLE,
        }
        for capture, asset_id in captures
    }

    @app.get("/api/server/ping")
    async def ping() -> dict[str, str]:
        return {"res": "pong"}

    @app.get("/api/server/version")
    async def version() -> dict[str, int | None]:
        return {"major": 3, "minor": 4, "patch": 2, "prerelease": None, "featureLevel": 1}

    @app.get("/api/api-keys/me")
    async def permissions() -> dict[str, list[str]]:
        return {"permissions": _PERMISSIONS}

    @app.get("/api/users/me")
    async def current_user() -> dict[str, str | bool]:
        return {"id": _ACCOUNT, "isAdmin": False}

    @app.get("/api/people")
    async def people() -> dict[str, object]:
        return {"people": _PEOPLE, "total": len(_PEOPLE), "hidden": 0, "hasNextPage": False}

    @app.post("/api/search/metadata")
    async def search(request: Request) -> dict[str, object]:
        body = await request.json()
        filters = body["filter"]
        windows = [
            (
                datetime.fromisoformat(branch["takenAt"]["gte"]),
                datetime.fromisoformat(branch["takenAt"]["lt"]),
            )
            for branch in filters["or"]
        ]
        hits = [
            assets[asset_id]
            for capture, asset_id in captures
            if people_ids.intersection(filters["personIds"]["any"])
            and any(start <= capture < end for start, end in windows)
        ]
        offset = int(body.get("cursor", "0"))
        end = offset + min(body["size"], 65)
        return {
            "assets": {
                "items": hits[offset:end],
                "nextCursor": str(end) if end < len(hits) else None,
                "nextPage": None,
            }
        }

    @app.get("/api/people/{person_id}/thumbnail")
    async def person_thumbnail(person_id: UUID) -> Response:
        if str(person_id) not in people_ids:
            raise HTTPException(status_code=404)
        return Response(png, media_type="image/png")

    @app.get("/api/assets/{asset_id}/thumbnail")
    async def asset_thumbnail(
        asset_id: UUID,
        size: Literal["thumbnail", "preview"],
    ) -> Response:
        if asset_id not in assets:
            raise HTTPException(status_code=404)
        return Response(png, media_type="image/png")

    return app


@contextmanager
def _serve(app: FastAPI) -> Iterator[str]:
    with socket(AF_INET, SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = Server(Config(app, log_level="warning", timeout_graceful_shutdown=5))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 15
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "Local server failed to start"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "Local server failed to shut down"


@pytest.fixture
def chromium_page(request: pytest.FixtureRequest) -> Page:
    pytest.importorskip("pytest_playwright", reason="Install the pytest-playwright dev dependency.")
    if request.getfixturevalue("browser_name") != "chromium":
        pytest.skip("The gallery browser suite targets Chromium.")
    page: Page = request.getfixturevalue("page")
    return page


@pytest.fixture
def gallery_url(tmp_path: Path, chromium_page: Page) -> Iterator[str]:
    # Launch the browser first, so missing browser tooling cannot leave servers running.
    with _serve(_fake_immich()) as immich_url:
        app = create_app(
            Settings(
                data_dir=tmp_path,
                immich_url=immich_url,
                immich_api_key=SecretStr("synthetic-e2e-key"),
                immich_api_key_file=None,
                immich_ca_bundle=None,
                discovery_max_results=2000,
                timezone="UTC",
                trusted_proxies="",
            )
        )
        with _serve(app) as url:
            report: ConnectionReport | None = app.state.connection_report
            deadline = monotonic() + 15
            while report is None and monotonic() < deadline:
                sleep(0.02)
                report = app.state.connection_report
            assert report is not None, "The startup connection check did not complete"
            assert report.status.value == "warning"
            assert {finding.code for finding in report.findings} == {"plain_http"}
            yield url
