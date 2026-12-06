# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-06
- **Last agent:** Codex
- **Active milestone:** v0.1.0 – Foundation
- **Current branch:** `feat/7-sqlite-persistence`
- **Related issues:** #7 (persistence), #5 (connection test), #6 (auth)
- [PR #29](https://github.com/dr3as/immich-memories/pull/29) is open with the
  review findings addressed. The branch is based on `main` at `1021626`.
- Claude Code regenerated the canonical `uv.lock` in `32a186b`. The review
  follow-up preserves that file.

## Recently completed

- Recorded the owner's accepted ADR-0007 (Alembic and SQLAlchemy 2.x).
- Added the Core schema and a synchronous SQLite engine using stdlib sqlite3.
  Startup verifies the revision, checks the data directory, and migrates in
  place. Non-empty upgrades take a SQLite backup and keep three copies.
- Added migration, schema parity, permissions, PRAGMA, constraint and security
  tests using synthetic data. No HTTP routes were added.
- Replaced the custom collation with a plain unique `username_key`, derived by
  `normalize_username()` using NFKC and case folding. Seeded the settings
  singleton from its column defaults. Added class-only startup diagnostics and
  tests for plain-SQLite maintenance and complete migration rollback.

## Tests actually executed (Codex sandbox, Python 3.13.5)

Used the cached environment with the exact locked package versions. The canonical
lock prefers a SQLAlchemy wheel the sandbox cannot fetch, so these checks ran
with `UV_NO_SYNC=1`.

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 35 files already formatted |
| `uv run mypy` | Success: no issues found in 19 source files |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | 117 passed, 5 deselected, 1 warning in 2.73s |
| `uv run bandit -r app` | No issues identified |

The filter excludes the TestClient cases affected by the sandbox's socketpair
restriction. The warning is the existing Starlette HTTPX TestClient deprecation.

## Outstanding security concerns and limitations

- #6 adds sessions, password hashing and local first-login bootstrap. It must
  land before any photo routes. The app still exposes only `/healthz`.
- Exclusions and profiles are shared under the unconfirmed ADR-0006 assumption.
- The database and backup are on the data volume. File permissions do not
  encrypt them. Snapshots must contain only export preferences and profile fields.
- #6 must use `normalize_username()` for lookups and keep the display username
  and key in sync on writes. The initial migration changed during review, so use
  a fresh disposable database when testing after a pre-review build.
- Live Immich verification remains #22. Plain HTTP is still allowed for LAN
  servers. The connection test in #5 will show the warning.

## Recommended next task

Review the issue #7 PR and CI. Continue with #5 and then #6. Discovery stays in #9.

## Files currently being modified

None. PR #29 is ready for re-review.
