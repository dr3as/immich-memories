"""Run the read-only Immich readiness checks and record the verified account."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path
from uuid import UUID

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.database import create_database_engine
from app.database.schema import instance
from app.services.immich import (
    MINIMUM_VERSION,
    ImmichAuthenticationError,
    ImmichClient,
    ImmichConfigurationError,
    ImmichConnectionError,
    ImmichError,
    ImmichRedirectError,
    ImmichSchemaError,
    ImmichTimeoutError,
    ImmichTLSConfigurationError,
    ImmichTLSError,
)

REQUIRED_PERMISSIONS = frozenset(
    {"user.read", "person.read", "asset.read", "asset.view", "asset.download"}
)
_PERMISSION_NAME = re.compile(r"[a-z][A-Za-z0-9]*(?:\.[A-Za-z0-9]+)+", re.ASCII)
# Inherit the production server handler so successful checks are visible at INFO.
_logger = logging.getLogger("uvicorn.error").getChild("immich_connection")


class Status(StrEnum):
    OK = "ok"
    WARNING = "warning"
    ERROR = "error"


class ExitCode(IntEnum):
    OK = 0
    WARNING = 1
    ERROR = 2


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    severity: Status
    message: str


@dataclass(frozen=True, slots=True)
class ConnectionReport:
    findings: tuple[Finding, ...]

    @property
    def status(self) -> Status:
        if any(f.severity is Status.ERROR for f in self.findings):
            return Status.ERROR
        if any(f.severity is Status.WARNING for f in self.findings):
            return Status.WARNING
        return Status.OK

    @property
    def exit_code(self) -> ExitCode:
        return ExitCode[self.status.name]

    @classmethod
    def error(cls, code: str, message: str) -> ConnectionReport:
        return cls((Finding(code, Status.ERROR, message),))


def log_report(report: ConnectionReport) -> None:
    for finding in report.findings:
        level = {
            Status.OK: logging.INFO,
            Status.WARNING: logging.WARNING,
            Status.ERROR: logging.ERROR,
        }[finding.severity]
        _logger.log(
            level, "Immich connection check code=%s severity=%s", finding.code, finding.severity
        )


def _record_identity(data_dir: Path, user_id: UUID, version: str) -> bool:
    engine = create_database_engine(data_dir)
    try:
        statement = insert(instance).values(id=1, immich_user_id=user_id, last_seen_version=version)
        upsert = statement.on_conflict_do_update(
            index_elements=[instance.c.id],
            set_={"last_seen_version": statement.excluded.last_seen_version},
            where=instance.c.immich_user_id == user_id,
        ).returning(instance.c.id)
        with engine.begin() as connection:
            return connection.execute(upsert).scalar_one_or_none() is not None
    finally:
        engine.dispose()


def _client_error(error: ImmichError, step: str) -> Finding:
    if isinstance(error, ImmichTimeoutError):
        code, message = "timeout", "Immich did not respond in time. Check the server and network."
    elif isinstance(error, ImmichConnectionError):
        code, message = (
            "connection_failed",
            "Could not connect to Immich. Check its host, port and network.",
        )
    elif isinstance(error, (ImmichTLSError, ImmichTLSConfigurationError)):
        code = "tls_failed"
        message = "Check the Immich certificate and IMMICH_MEMORIES_IMMICH_CA_BUNDLE."
    elif isinstance(error, ImmichRedirectError):
        code = "redirect"
        message = (
            "Immich redirected the request. Check the configured URL and reverse-proxy path prefix."
        )
    elif isinstance(error, ImmichAuthenticationError):
        if step == "key":
            code = "key_rejected"
            message = (
                "The Immich API key is invalid or revoked. Replace IMMICH_MEMORIES_IMMICH_API_KEY "
                "or the key in IMMICH_MEMORIES_IMMICH_API_KEY_FILE."
            )
        else:
            code = "access_denied"
            message = (
                "Immich denied access. Check the reverse proxy and the key's user.read permission."
            )
    elif isinstance(error, ImmichConfigurationError):
        code = "invalid_configuration"
        message = "Check IMMICH_MEMORIES_IMMICH_URL and IMMICH_MEMORIES_IMMICH_API_KEY."
    elif isinstance(error, ImmichSchemaError):
        code = "invalid_response"
        message = "Immich returned an unexpected response. Check the base URL and server version."
    else:
        code = "request_failed"
        message = "Immich could not complete the check. Check the server and reverse proxy."
    return Finding(code, Status.ERROR, message)


async def check_connection(
    settings: Settings, client: ImmichClient | None = None
) -> ConnectionReport:
    """Check configuration, server and key, then atomically record the account."""

    url, key = settings.immich_url, settings.immich_api_key
    missing = [
        name
        for name, value in (
            ("IMMICH_MEMORIES_IMMICH_URL", url),
            ("IMMICH_MEMORIES_IMMICH_API_KEY", key),
        )
        if value is None
    ]
    if url is None or key is None:
        return ConnectionReport.error("missing_configuration", "Set " + ", ".join(missing) + ".")

    findings: list[Finding] = []
    owns_client = client is None
    step = "ping"
    try:
        if client is None:
            client = ImmichClient(settings)
        try:
            await client.ping()
            step = "version"
            version = await client.server_version()
            found = f"{version.major}.{version.minor}.{version.patch}"
            if version.prerelease is not None:
                found += f"-prerelease.{version.prerelease}"
            if not version.supported:
                minimum = ".".join(map(str, MINIMUM_VERSION))
                return ConnectionReport.error(
                    "unsupported_version", f"Upgrade Immich from {found} to {minimum} or later."
                )

            step = "key"
            permissions = set((await client.api_key_info()).permissions)
            absent = REQUIRED_PERMISSIONS - permissions
            if "all" not in permissions and absent:
                return ConnectionReport.error(
                    "missing_permissions",
                    "Grant these Immich permissions: " + ", ".join(sorted(absent)) + ".",
                )
            if "all" in permissions:
                findings.append(
                    Finding(
                        "all_permission",
                        Status.WARNING,
                        "Replace the all-access Immich key with a scoped key.",
                    )
                )
            extras = permissions - REQUIRED_PERMISSIONS - {"all"}
            if extras:
                # Only display scope-shaped identifiers, never a reflected credential.
                names = sorted(
                    name
                    for name in extras
                    if len(name) <= 80
                    and _PERMISSION_NAME.fullmatch(name)
                    and key.get_secret_value() not in name
                )
                message = "Remove extra Immich permissions"
                if names:
                    message += ": " + ", ".join(names)
                findings.append(Finding("extra_permissions", Status.WARNING, message + "."))

            step = "identity"
            account = await client.current_user()
        finally:
            if owns_client:
                await client.aclose()
    except ImmichError as exc:
        return ConnectionReport((*findings, _client_error(exc, step)))

    try:
        matches = await asyncio.to_thread(_record_identity, settings.data_dir, account.id, found)
    except (SQLAlchemyError, OSError):
        return ConnectionReport(
            (
                *findings,
                Finding(
                    "identity_storage_failed",
                    Status.ERROR,
                    "Check database access in IMMICH_MEMORIES_DATA_DIR.",
                ),
            )
        )
    if not matches:
        return ConnectionReport(
            (
                *findings,
                Finding(
                    "identity_changed",
                    Status.ERROR,
                    "Connected Immich account changed. Exclusions and hashes refer to the "
                    "previous account. "
                    "Restore the previous connection. Searches must remain disabled until an "
                    "admin resolves it.",
                ),
            )
        )

    if account.is_admin:
        findings.append(
            Finding("admin_account", Status.WARNING, "Use an Immich key from a non-admin account.")
        )
    if url.startswith("http://"):
        findings.append(
            Finding("plain_http", Status.WARNING, "Use HTTPS to protect the Immich key in transit.")
        )
    if not findings:
        findings.append(
            Finding("connection_ok", Status.OK, "Immich connection and key permissions verified.")
        )
    return ConnectionReport(tuple(findings))
