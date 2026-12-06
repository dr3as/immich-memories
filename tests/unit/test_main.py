import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.main import SECURITY_HEADERS, create_app


def _client() -> TestClient:
    return TestClient(create_app())


def test_healthz() -> None:
    response = _client().get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_security_headers_present() -> None:
    response = _client().get("/healthz")
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value


def test_security_headers_on_404() -> None:
    response = _client().get("/does-not-exist")
    assert response.status_code == 404
    assert (
        response.headers["Content-Security-Policy"] == SECURITY_HEADERS["Content-Security-Policy"]
    )


def test_api_docs_disabled() -> None:
    client = _client()
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_startup_fails_on_invalid_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMICH_MEMORIES_TIMEZONE", "Not/AZone")
    with pytest.raises(ConfigError, match="IMMICH_MEMORIES_TIMEZONE"):
        create_app()


def test_startup_fails_on_unreadable_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMICH_MEMORIES_IMMICH_API_KEY_FILE", "/nonexistent/immich_api_key")
    with pytest.raises(ConfigError, match="Cannot read IMMICH_MEMORIES_IMMICH_API_KEY_FILE"):
        create_app()


def test_healthz_reveals_no_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMICH_MEMORIES_IMMICH_URL", "https://immich.example.lan")
    response = TestClient(create_app()).get("/healthz")
    assert response.json() == {"status": "ok"}
    assert "immich.example.lan" not in response.text
