import asyncio
import re
from pathlib import Path
from typing import cast

import httpx
import pytest

from app.config import load_settings
from app.services.immich import OPERATIONS, ImmichClient, ImmichOperationError, ThumbnailSize


def _unexpected_request(request: httpx.Request) -> httpx.Response:
    pytest.fail("A non-allowlisted request reached the transport")


def _client() -> ImmichClient:
    return ImmichClient(
        load_settings(immich_url="https://immich.example.invalid", immich_api_key="fixture-only"),
        transport=httpx.MockTransport(_unexpected_request),
    )


def test_allowlist_matches_contract() -> None:
    guide = Path(__file__).parents[2] / "docs" / "IMMICH_API.md"
    rows = re.findall(r"^\| [^`\n]+ \| `([A-Z]+) (/api/[^`]+)`", guide.read_text(), re.MULTILINE)
    documented = {(method, path.split("?", 1)[0]) for method, path in rows}
    assert documented == set(OPERATIONS)


def test_every_other_method_or_template_is_refused_before_io() -> None:
    async def run() -> None:
        async with _client() as client:
            methods = {
                "GET",
                "HEAD",
                "POST",
                "PUT",
                "PATCH",
                "DELETE",
                "OPTIONS",
                "TRACE",
                "CONNECT",
            }
            paths = {path for _, path in OPERATIONS} | {
                "/api/assets",
                "/api/people/{id}",
                "/api/albums",
                "/api/search",
                "/api/asset",
                "/api/auth/login",
                "https://elsewhere.example.invalid/api/users/me",
                "//elsewhere.example.invalid/api/users/me",
                "/api/users/me?anything=else",
                "/api/../users/me",
            }
            for method in methods:
                for path in paths:
                    if (method, path) not in OPERATIONS:
                        with pytest.raises(ImmichOperationError, match="not allowlisted"):
                            await client._request(method, path)

    asyncio.run(run())


def test_invalid_asset_and_person_ids_and_thumbnail_size_stop_before_io() -> None:
    async def run() -> None:
        async with _client() as client:
            for method in (client.asset_info, client.person_thumbnail):
                with pytest.raises(ImmichOperationError, match="UUID"):
                    await method("../users/me")
            with pytest.raises(ImmichOperationError, match="UUID"):
                await client.download_original("../users/me", edited=False)
            with pytest.raises(ImmichOperationError, match="UUID"):
                await client.asset_thumbnail("not-a-uuid", size="preview")
            with pytest.raises(ImmichOperationError, match="size"):
                await client.asset_thumbnail(
                    "3f2b8c1e-5d4a-4b7e-9c2f-1a6d8e0b4c71", size=cast(ThumbnailSize, "fullsize")
                )

    asyncio.run(run())


def test_required_permissions_match_contract() -> None:
    from app.services.connection import REQUIRED_PERMISSIONS

    guide = Path(__file__).parents[2] / "docs" / "IMMICH_API.md"
    text = guide.read_text()
    minimum = text.split("**Minimum API key permissions:**", 1)[1].split(". No admin", 1)[0]
    assert set(re.findall(r"`([a-z.]+)`", minimum)) == REQUIRED_PERMISSIONS
    rows = re.findall(r"^\| .* \| `([a-z.]+)` \| key \|$", text, re.MULTILINE)
    assert set(rows) == REQUIRED_PERMISSIONS
