"""Run the Immich connection check from the command line."""

import asyncio

from app.config import ConfigError, load_settings
from app.database import DatabaseStartupError, initialize_database
from app.services.connection import ConnectionReport, check_connection


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError:
        report = ConnectionReport.error(
            "invalid_configuration", "Check the Immich Memories environment settings."
        )
    else:
        try:
            initialize_database(settings.data_dir)
        except DatabaseStartupError:
            report = ConnectionReport.error(
                "identity_storage_failed", "Check database access in IMMICH_MEMORIES_DATA_DIR."
            )
        else:
            report = asyncio.run(check_connection(settings))

    print(f"Immich connection: {report.status}")
    for finding in report.findings:
        print(f"[{finding.severity}] {finding.code}: {finding.message}")
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
