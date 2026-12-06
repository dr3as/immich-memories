from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

FAKE_KEY = "test-api-key-not-real"  # synthetic test value


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith("IMMICH_MEMORIES_"):
            monkeypatch.delenv(name)


def test_defaults_are_unconfigured() -> None:
    settings = Settings()
    assert settings.immich_url is None
    assert settings.immich_configured is False
    assert settings.timezone == "UTC"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://immich.example.lan/", "https://immich.example.lan"),
        ("http://192.168.1.10:2283", "http://192.168.1.10:2283"),
        ("  https://photos.example.com/immich  ", "https://photos.example.com/immich"),
    ],
)
def test_valid_immich_urls(raw: str, expected: str) -> None:
    assert Settings(immich_url=raw).immich_url == expected


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://immich.example.lan",
        "file:///etc/passwd",
        "https://",
        "https://user:pass@immich.example.lan",
        "https://immich.example.lan/?redirect=http://evil.example",
        "https://immich.example.lan/#frag",
        "immich.example.lan",
    ],
)
def test_invalid_immich_urls(raw: str) -> None:
    with pytest.raises(ValidationError):
        Settings(immich_url=raw)


def test_api_key_from_env_is_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMMICH_MEMORIES_IMMICH_API_KEY", FAKE_KEY)
    settings = Settings()
    assert settings.immich_api_key is not None
    assert settings.immich_api_key.get_secret_value() == FAKE_KEY
    assert FAKE_KEY not in repr(settings)
    assert FAKE_KEY not in str(settings.model_dump())


def test_api_key_from_file(tmp_path: Path) -> None:
    secret = tmp_path / "immich_api_key"
    secret.write_text(FAKE_KEY + "\n", encoding="utf-8")
    settings = Settings(immich_url="https://immich.example.lan", immich_api_key_file=secret)
    assert settings.immich_api_key is not None
    assert settings.immich_api_key.get_secret_value() == FAKE_KEY
    assert settings.immich_configured is True


def test_api_key_env_and_file_conflict(tmp_path: Path) -> None:
    secret = tmp_path / "immich_api_key"
    secret.write_text(FAKE_KEY, encoding="utf-8")
    with pytest.raises(ValidationError):
        Settings(immich_api_key=FAKE_KEY, immich_api_key_file=secret)


def test_missing_secret_file_does_not_leak(tmp_path: Path) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings(immich_api_key_file=tmp_path / "missing")
    assert "FileNotFoundError" in str(excinfo.value)


def test_empty_secret_file_rejected(tmp_path: Path) -> None:
    secret = tmp_path / "empty"
    secret.write_text("  \n", encoding="utf-8")
    with pytest.raises(ValidationError):
        Settings(immich_api_key_file=secret)


def test_oversized_secret_file_rejected(tmp_path: Path) -> None:
    secret = tmp_path / "huge"
    secret.write_text("x" * 5000, encoding="utf-8")
    with pytest.raises(ValidationError):
        Settings(immich_api_key_file=secret)


def test_validation_error_does_not_echo_input(monkeypatch: pytest.MonkeyPatch) -> None:
    bad_url = "https://user:hunter2@immich.example.lan"
    monkeypatch.setenv("IMMICH_MEMORIES_IMMICH_URL", bad_url)
    with pytest.raises(ValidationError) as excinfo:
        Settings()
    assert "hunter2" not in str(excinfo.value)


def test_timezone_validation() -> None:
    assert Settings(timezone="Europe/Oslo").tzinfo.key == "Europe/Oslo"
    with pytest.raises(ValidationError):
        Settings(timezone="Mars/Olympus_Mons")
