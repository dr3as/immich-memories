# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-07
- **Last agent:** Codex
- **Active milestone:** v0.1.0 – Foundation
- **Current branch:** `feat/5-connection-test` from `main` at `81632e2`
- **Related issues:** #5 (connection checks), #6 (auth), #9 (discovery)
- PRs #27 and #29 are merged. PR #30 is ready for re-review.

## Recently completed

- Added an immutable Immich connection report, background startup check and
  `python -m app.check_connection` CLI. Startup publishes the report on
  `app.state.connection_report` and logs finding codes and severities.
- The check verifies the server, key, scopes and account with the existing
  read-only allowlist. It warns about `all`, excess scopes, admin accounts and
  plain HTTP. It uses the merged database schema and adds no HTTP routes.
- A conditional SQLite upsert records the account UUID and version. A mismatch
  preserves the saved identity and produces a blocking finding. ADR-0014
  proposes the account UUID as the available identity boundary.
- Addressed PR #30 feedback. URL normalization preserves plain-HTTP warnings,
  certificate failures stop immediately, unexpected startup check failures
  produce a sanitized report, and key rejection mentions both key settings.

## Tests actually executed (Codex sandbox, Python 3.13.5)

Used the cached locked environment with `UV_NO_SYNC=1`.

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 38 files already formatted |
| `uv run mypy` | Success: no issues found in 22 source files |
| `timeout 15s uv run pytest` | Exit 124 at the existing Starlette TestClient cases |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | 155 passed, 5 deselected, 1 warning in 3.88s |
| `uv run bandit -r app` | No issues identified |
| `timeout 20s uv run pip-audit --strict` | Exit 1. Sandbox DNS could not resolve PyPI. |

The sandbox blocks the socketpair wakeup used by TestClient. The connection
tests execute the same SQLite transaction inline when this restriction prevents a
thread wakeup. CI can exercise the real thread handoff and run the full suite and
audit. The warning is the existing Starlette HTTPX TestClient deprecation.

## Outstanding security concerns and limitations

- #6 adds sessions, password hashing and first-login bootstrap. It must create
  each user’s settings in the same transaction and scope settings, exclusions,
  profiles and jobs to their owner. Readers must use stored settings.
- #6 should use `normalize_username()` both for lookup and for the stored key.
  #6/#15 must remove export files and job rows before deleting a user with jobs.
- Only `/healthz` is exposed. The connection UI and admin identity resolution
  are future work. Before searching, #9 must call `GET /users/me` and compare
  its UUID with the saved instance row. Refuse if the row is missing, the UUID
  differs, or verification fails. Do not rely on `app.state.connection_report`.
- Identical account UUIDs on cloned servers cannot be distinguished with the
  allowlisted endpoints. Live Immich verification remains #22.
- Plain HTTP is allowed on a LAN and generates a warning. SQLite backups share
  the data volume and rely on file permissions for local protection.

## Recommended next task

Review the issue #5 PR and CI, then implement #6. Discovery stays in #9.

## Files currently being modified

None. PR #30 is ready for re-review.
