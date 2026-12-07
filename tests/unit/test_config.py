import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import ConfigError, Settings, load_settings

FAKE_KEY = "test-api-key-not-real"  # synthetic test value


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
        ("HTTP://IMMICH.example.lan", "http://immich.example.lan"),
        ("Http://IMMICH.example.lan:2283/Proxy/", "http://immich.example.lan:2283/Proxy"),
        ("Http://[FE80::1%25Eth0]:2283", "http://[fe80::1%25Eth0]:2283"),
        ("  https://photos.example.com/immich  ", "https://photos.example.com/immich"),
        ("https://[2001:db8::10]:2283", "https://[2001:db8::10]:2283"),
        ("http://[::1]", "http://[::1]"),
        ("https://proxy.example.lan/immich/", "https://proxy.example.lan/immich"),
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
        "https://immich.example.lan:bad",
        "https://immich.example.lan:70000",
        "https://@immich.example.lan",
        "https://:@immich.example.lan",
        "https://immich.exa mple.lan",
        "https://immich.example.lan/\x00",
        "https://immich.example.lan/\napi",
        "https://immich.example.lan/?",
        "https://immich.example.lan/#",
        "https://immich.example.lan?",
        "https://immich.example.lan:",
        "https://[::1]:",
        "https://immich.example.lan\\evil.example",
        "https://immich.example.lan/a\\b",
        "https://[not-ipv6",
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


@pytest.mark.parametrize("bad_key", ["", "   ", "two words", "line1\nline2", "tab\there"])
def test_inline_api_key_rules(bad_key: str) -> None:
    with pytest.raises(ValidationError):
        Settings(immich_api_key=bad_key)


@pytest.mark.parametrize("content", ["two words", "line1\nline2\n"])
def test_file_api_key_same_rules(tmp_path: Path, content: str) -> None:
    secret = tmp_path / "key"
    secret.write_text(content, encoding="utf-8")
    with pytest.raises(ValidationError):
        Settings(immich_api_key_file=secret)


def test_secret_file_invalid_utf8(tmp_path: Path) -> None:
    secret = tmp_path / "key"
    secret.write_bytes(b"\xff\xfe\xfa")
    with pytest.raises(ValidationError, match="UTF-8"):
        Settings(immich_api_key_file=secret)


def test_secret_file_must_be_regular_file(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="regular file"):
        Settings(immich_api_key_file=tmp_path)


def test_secret_file_fifo_does_not_block(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    with pytest.raises(ValidationError, match="regular file"):
        Settings(immich_api_key_file=fifo)


def _assert_sanitized(exc: ConfigError, caplog: pytest.LogCaptureFixture) -> None:
    assert FAKE_KEY not in str(exc)
    assert FAKE_KEY not in caplog.text
    assert exc.__context__ is None
    assert exc.__cause__ is None


def test_load_settings_conflict_is_sanitized_direct(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = tmp_path / "key"
    secret.write_text("other-synthetic-key", encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        load_settings(immich_api_key=FAKE_KEY, immich_api_key_file=secret)
    _assert_sanitized(excinfo.value, caplog)
    assert "IMMICH_API_KEY_FILE" in str(excinfo.value)


def test_load_settings_conflict_is_sanitized_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = tmp_path / "key"
    secret.write_text("other-synthetic-key", encoding="utf-8")
    monkeypatch.setenv("IMMICH_MEMORIES_IMMICH_API_KEY", FAKE_KEY)
    monkeypatch.setenv("IMMICH_MEMORIES_IMMICH_API_KEY_FILE", str(secret))
    with pytest.raises(ConfigError) as excinfo:
        load_settings()
    _assert_sanitized(excinfo.value, caplog)


def test_load_settings_names_the_setting(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("IMMICH_MEMORIES_IMMICH_URL", f"https://{FAKE_KEY}@immich.example.lan")
    with pytest.raises(ConfigError) as excinfo:
        load_settings()
    _assert_sanitized(excinfo.value, caplog)
    assert "IMMICH_MEMORIES_IMMICH_URL" in str(excinfo.value)


def test_url_parser_error_does_not_leak_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # urlsplit() rejects this netloc with a message that echoes it, credentials included.
    monkeypatch.setenv(
        "IMMICH_MEMORIES_IMMICH_URL", f"https://user:{FAKE_KEY}@immich.ex\uff03ample.lan"
    )
    with pytest.raises(ConfigError) as excinfo:
        load_settings()
    _assert_sanitized(excinfo.value, caplog)
    assert "IMMICH_MEMORIES_IMMICH_URL" in str(excinfo.value)


def test_secret_file_errors_do_not_reveal_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret_dir = tmp_path / "private-location-name"
    secret_dir.mkdir()
    with pytest.raises(ConfigError) as excinfo:
        load_settings(immich_api_key_file=secret_dir / "missing")
    assert "private-location-name" not in str(excinfo.value)
    assert "private-location-name" not in caplog.text
    assert "IMMICH_MEMORIES_IMMICH_API_KEY_FILE" in str(excinfo.value)


def test_non_value_errors_use_controlled_text(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings(timezone={"nested": FAKE_KEY})
    _assert_sanitized(excinfo.value, caplog)
    assert "invalid value (string_type)" in str(excinfo.value)


@pytest.mark.parametrize("raw", ["0", "10001", "1.5", "bad"])
def test_discovery_result_cap_rejects_invalid_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("IMMICH_MEMORIES_DISCOVERY_MAX_RESULTS", raw)
    with pytest.raises(ConfigError, match="IMMICH_MEMORIES_DISCOVERY_MAX_RESULTS"):
        load_settings()


@pytest.mark.parametrize(("raw", "expected"), [(None, 2000), ("1", 1), ("10000", 10000)])
def test_discovery_result_cap_loads_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: int
) -> None:
    monkeypatch.delenv("IMMICH_MEMORIES_DISCOVERY_MAX_RESULTS", raising=False)
    if raw is not None:
        monkeypatch.setenv("IMMICH_MEMORIES_DISCOVERY_MAX_RESULTS", raw)
    assert load_settings().discovery_max_results == expected
