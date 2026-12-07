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
from ipaddress import ip_address, ip_network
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


_KEY_FILE_SETTING = f"{ENV_PREFIX}IMMICH_API_KEY_FILE"


def _read_secret_file(path: Path) -> SecretStr:
    """Read a small secret file with a hard size bound.

    Error messages name the setting, never the path or the contents.

    Only regular files are accepted (no FIFOs, devices or directories). The file is
    opened non-blocking so a FIFO cannot hang startup, and at most
    ``MAX_SECRET_FILE_BYTES + 1`` bytes are read regardless of what ``stat`` says.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise ConfigError(f"Cannot read {_KEY_FILE_SETTING}: {type(exc).__name__}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ConfigError(f"{_KEY_FILE_SETTING} is not a regular file")
        raw = os.read(fd, MAX_SECRET_FILE_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f"Cannot read {_KEY_FILE_SETTING}: {type(exc).__name__}") from None
    finally:
        os.close(fd)
    if len(raw) > MAX_SECRET_FILE_BYTES:
        raise ConfigError(f"{_KEY_FILE_SETTING} is too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError(f"{_KEY_FILE_SETTING} is not valid UTF-8") from None
    try:
        return SecretStr(_validate_secret_text(text))
    except ValueError as exc:
        raise ConfigError(f"Invalid {_KEY_FILE_SETTING}: {exc}") from None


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
    immich_max_download_bytes: int = Field(
        default=64 * 1024 * 1024,
        gt=0,
        description="Maximum bytes per Immich download or thumbnail.",
    )
    max_export_bytes: int = Field(default=2 * 1024**3, gt=0)
    max_image_pixels: int = Field(default=100_000_000, gt=0)
    discovery_max_results: int = Field(default=2_000, ge=1, le=10_000)
    session_idle_seconds: int = Field(default=7200, gt=0, le=2592000)
    session_absolute_seconds: int = Field(default=86400, gt=0, le=2592000)
    trusted_proxies: str = ""
    timezone: str = "UTC"

    @field_validator("trusted_proxies")
    @classmethod
    def _validate_trusted_proxies(cls, value: str) -> str:
        if not value.strip():
            return ""
        try:
            return ",".join(
                str(ip_network(entry) if "/" in entry else ip_address(entry))
                for entry in (part.strip() for part in value.split(","))
            )
        except ValueError:
            raise ValueError("Trusted proxies must be comma-separated IPs or CIDRs") from None

    @model_validator(mode="after")
    def _validate_session_timeouts(self) -> Settings:
        if self.session_idle_seconds > self.session_absolute_seconds:
            raise ValueError(
                "IMMICH_MEMORIES_SESSION_IDLE_SECONDS must not exceed "
                "IMMICH_MEMORIES_SESSION_ABSOLUTE_SECONDS"
            )
        return self

    data_dir: Path = Path("/data")

    @field_validator("immich_url")
    @classmethod
    def _validate_immich_url(cls, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        value = value.strip()
        if _has_space_or_control(value):
            raise ValueError("Immich URL must not contain whitespace or control characters")
        if any(ch in value for ch in "?#\\"):
            raise ValueError("Immich URL must not contain '?', '#' or backslashes")
        # urllib's own error messages can echo the input (including credentials),
        # so every parser error is replaced by a fixed message.
        try:
            parts = urlsplit(value)
            hostname = parts.hostname
            parts.port  # noqa: B018 - accessing .port validates it
        except ValueError:
            raise ValueError("Immich URL could not be parsed") from None
        if parts.scheme not in {"http", "https"}:
            raise ValueError("Immich URL must use http or https")
        if "@" in parts.netloc:
            raise ValueError("Immich URL must not contain credentials")
        if not hostname:
            raise ValueError("Immich URL must include a host name")
        if parts.netloc.endswith(":"):
            raise ValueError("Immich URL has an empty port")
        authority = parts.netloc.lower()
        if parts.netloc.startswith("["):
            # The IPv6 interface identifier is case-sensitive.
            address, delimiter, zone = parts.netloc.partition("%")
            authority = address.lower() + delimiter + zone
        return parts._replace(netloc=authority, path=parts.path.rstrip("/")).geturl()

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
    """Render one validation error from controlled text only.

    ``value_error`` messages come from this module's validators, which only raise
    fixed strings. Every other Pydantic message is replaced by its error type, since
    built-in messages are not guaranteed to be free of input.
    """
    loc = error.get("loc") or ()
    name = f"{ENV_PREFIX}{str(loc[0]).upper()}" if loc else "configuration"
    if error.get("type") == "value_error":
        return f"{name}: {error.get('msg', 'invalid value')}"
    return f"{name}: invalid value ({error.get('type', 'unknown')})"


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
