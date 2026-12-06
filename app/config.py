"""Application configuration.

All settings come from environment variables prefixed with ``IMMICH_MEMORIES_``.
Secrets can alternatively be read from files (for example Docker secrets) using the
matching ``*_FILE`` variable. Secrets are held as ``SecretStr`` so they are never
shown in ``repr()``, logs or error messages.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_SECRET_FILE_BYTES = 4096


class ConfigError(ValueError):
    """Raised when the configuration is invalid."""


def _read_secret_file(path: Path) -> SecretStr:
    try:
        if path.stat().st_size > MAX_SECRET_FILE_BYTES:
            raise ConfigError(f"Secret file is too large: {path}")
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        # Only the path and error class are reported, never file contents.
        raise ConfigError(f"Cannot read secret file {path}: {type(exc).__name__}") from None
    if not value:
        raise ConfigError(f"Secret file is empty: {path}")
    return SecretStr(value)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="IMMICH_MEMORIES_",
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
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"}:
            raise ValueError("Immich URL must use http or https")
        if not parts.hostname:
            raise ValueError("Immich URL must include a host name")
        if parts.username or parts.password:
            raise ValueError("Immich URL must not contain credentials")
        if parts.query or parts.fragment:
            raise ValueError("Immich URL must not contain a query string or fragment")
        # Normalise: no trailing slash, the client appends API paths itself.
        return value.rstrip("/")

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
                    "Set either IMMICH_MEMORIES_IMMICH_API_KEY or "
                    "IMMICH_MEMORIES_IMMICH_API_KEY_FILE, not both"
                )
            self.immich_api_key = _read_secret_file(self.immich_api_key_file)
        return self

    @property
    def immich_configured(self) -> bool:
        return self.immich_url is not None and self.immich_api_key is not None

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@lru_cache
def get_settings() -> Settings:
    return Settings()
