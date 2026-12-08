import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.datastructures import FormData
from starlette.responses import Response

from app.core import auth_web
from app.core.auth import password_error


@pytest.mark.parametrize(
    ("new", "username", "current", "error"),
    [
        ("short", "fixture", "old password", "The new password must be 12 to 1024 characters."),
        ("x" * 1025, "fixture", "old password", "The new password must be 12 to 1024 characters."),
        (
            "admin",
            "fixture",
            "old password",
            "The new password must differ from the default password and your username.",
        ),
        (
            "Fixture Username",
            "fixture username",
            "old password",
            "The new password must differ from the default password and your username.",
        ),
        (
            "current fixture password",
            "fixture",
            "current fixture password",
            "The new password must differ from the current password.",
        ),
    ],
)
def test_password_error(new: str, username: str, current: str, error: str) -> None:
    assert password_error(new, username, current) == error


def test_password_confirmation_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    form = FormData(
        {
            "username": "Fixture",
            "new_password": "synthetic first password",
            "confirm_password": "synthetic different password",
        }
    )
    monkeypatch.setattr(auth_web, "read_form", AsyncMock(return_value=form))
    web = Mock(spec=auth_web.AuthWeb)
    web.session.return_value = SimpleNamespace(account=SimpleNamespace(username="Fixture"))
    web._password_page = AsyncMock(return_value=Response(status_code=400))
    request = Mock()
    response = asyncio.run(auth_web.AuthWeb.change_account(web, request))
    assert response.status_code == 400
    web._password_page.assert_awaited_once_with(request, "The new passwords do not match.", 400)
