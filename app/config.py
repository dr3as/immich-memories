"""Application configuration.

All settings come from environment variables prefixed with ``IMMICH_MEMORIES_``.
Secrets can alternatively be read from files (for example Docker secrets) using the
matching ``*_FILE`` variable. Secrets are held as ``SecretStr`` so they are never
shown in ``repr()``, logs or error messages.

Use :func:`load_settings` at startup: it turns validation failures into a sanitized
:class:`ConfigError` that never contains input values.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

ENV_PREFIX = "IMMICH_MEMORIES_"
MAX_SECRET_FILE_BYTES = 4096


class ConfigError(ValueError):
    """Raised when the configuration is invalid. Never contains secret values."""


def _has_space_or_control(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_secret_text(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("API key is empty")
    if _has_space_or_control(value):
        raise ValueError("API key must be a single token without whitespace or control characters")
    return value


def _read_secret_file(path: Path) -> SecretStr:
    """Read a small secret file with a hard size bound.

    Only regular files are accepted (no FIFOs, devices or directories). The file is
    opened non-blocking so a FIFO cannot hang startup, and at most
    ``MAX_SECRET_FILE_BYTES + 1`` bytes are read regardless of what ``stat`` says.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise ConfigError(f"Cannot read secret file {path}: {type(exc).__name__}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ConfigError(f"Secret file is not a regular file: {path}")
        raw = os.read(fd, MAX_SECRET_FILE_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f"Cannot read secret file {path}: {type(exc).__name__}") from None
    finally:
        os.close(fd)
    if len(raw) > MAX_SECRET_FILE_BYTES:
        raise ConfigError(f"Secret file is too large: {path}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError(f"Secret file is not valid UTF-8: {path}") from None
    try:
        return SecretStr(_validate_secret_text(text))
    except ValueError as exc:
        raise ConfigError(f"Invalid secret file {path}: {exc}") from None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        extra="ignore",
        hide_input_in_errors=True,
    )

    immich_url: str | None = Field(
        default=None,
        description="Base URL of the Immich server, e.g. https://immich.example.lan",
    )
    immich_api_key: SecretStr | None = None
    immich_api_key_file: Path | None = None
    immich_ca_bundle: Path | None = Field(
        default=None,
        description="Optional CA bundle for Immich servers using a private CA.",
    )
    timezone: str = "UTC"
    data_dir: Path = Path("/data")

    @field_validator("immich_url")
    @classmethod
    def _validate_immich_url(cls, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        value = value.strip()
        if _has_space_or_control(value):
            raise ValueError("Immich URL must not contain whitespace or control characters")
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"}:
            raise ValueError("Immich URL must use http or https")
        if "@" in parts.netloc:
            raise ValueError("Immich URL must not contain credentials")
        if not parts.hostname:
            raise ValueError("Immich URL must include a host name")
        try:
            parts.port  # noqa: B018 - accessing .port validates it
        except ValueError:
            raise ValueError("Immich URL has an invalid port") from None
        if parts.query or parts.fragment:
            raise ValueError("Immich URL must not contain a query string or fragment")
        # Normalise: no trailing slash, the client appends API paths itself.
        return value.rstrip("/")

    @field_validator("immich_api_key")
    @classmethod
    def _validate_api_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        return SecretStr(_validate_secret_text(value.get_secret_value()))

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Unknown timezone") from None
        return value

    @model_validator(mode="after")
    def _load_api_key_file(self) -> Settings:
        if self.immich_api_key_file is not None:
            if self.immich_api_key is not None:
                raise ValueError(
                    f"Set either {ENV_PREFIX}IMMICH_API_KEY or "
                    f"{ENV_PREFIX}IMMICH_API_KEY_FILE, not both"
                )
            self.immich_api_key = _read_secret_file(self.immich_api_key_file)
        return self

    @property
    def immich_configured(self) -> bool:
        return self.immich_url is not None and self.immich_api_key is not None

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _describe(error: Any) -> str:
    loc = error.get("loc") or ()
    name = f"{ENV_PREFIX}{str(loc[0]).upper()}" if loc else "configuration"
    return f"{name}: {error.get('msg', 'invalid value')}"


def load_settings(**overrides: Any) -> Settings:
    """Load settings, converting validation failures into a sanitized ConfigError.

    The original ``ValidationError`` is deliberately not chained: its structured
    ``errors()`` can contain input values, including secrets.
    """
    problems: str | None = None
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        details = exc.errors(include_url=False, include_input=False, include_context=False)
        problems = "; ".join(_describe(error) for error in details)
    message = f"Invalid configuration: {problems}"
    logger.error(message)
    raise ConfigError(message)
