# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-06
- **Last agent:** Codex
- **Active milestone:** v0.1.0 – Foundation
- **Current branch:** `feat/7-sqlite-persistence`
- **Related issues:** #7 (persistence), #5 (connection test), #6 (auth)
- PRs #27 and #28 are merged. Issue #7 starts from `main` at `1021626`.

## Recently completed

- Recorded the owner's accepted ADR-0007 (Alembic and SQLAlchemy 2.x).
- Added the Core schema and a synchronous SQLite engine using stdlib sqlite3.
  Startup verifies the revision, checks the data directory, and migrates in
  place. Non-empty upgrades take a SQLite backup and keep three copies.
- Added migration, schema parity, permissions, PRAGMA, constraint and security
  tests using synthetic data. No HTTP routes were added.

## Tests actually executed (Codex sandbox, Python 3.13.5)

| Command | Result |
|---|---|
| `uv lock --check` (offline) | Resolved 63 packages |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 35 files already formatted |
| `uv run mypy` | Exit 1 with 21 missing-dependency/type errors because SQLAlchemy and Alembic could not be installed |
| `uv run pytest` | Exit 2, three missing-dependency collection errors |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | Same collection errors, exit 2 |
| `uv run pytest tests/unit/test_config.py tests/unit/test_immich.py tests/security/test_immich_allowlist.py tests/security/test_no_telemetry.py` | 99 tests passed |
| `uv run bandit -r app` | No issues identified |
| `timeout 20s uv run pip-audit --strict` | Exit 1. Sandbox DNS could not resolve `pypi.org` |

The full dependency install needs PyPI. The lock uses PyPI release hashes and
passes the offline uv consistency check. Mypy, pytest and the dependency audit
must also run with the new dependencies installed. On this sandbox, TestClient
has a separate Unix socketpair wakeup restriction. Once dependencies are present,
use the documented `-k` filter above for local pytest.

## Outstanding security concerns and limitations

- #6 adds sessions, password hashing and local first-login bootstrap. It must
  land before any photo routes. The app still exposes only `/healthz`.
- Exclusions and profiles are shared under the unconfirmed ADR-0006 assumption.
- The database and backup are on the data volume. File permissions do not
  encrypt them. Snapshots must contain only export preferences and profile fields.
- Username uniqueness uses Unicode case folding registered by the app engine.
  Use that engine when maintaining the username index.
- Live Immich verification remains #22. Plain HTTP is still allowed for LAN
  servers. The connection test in #5 will show the warning.

## Recommended next task

Review the issue #7 PR and CI. Continue with #5 and then #6. Discovery stays in #9.

## Files currently being modified

None. Issue #7 is ready for review.
