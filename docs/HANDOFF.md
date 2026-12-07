# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-07
- **Last agent:** Codex
- **Current branch:** `feat/6-auth-core` from merged `main` at `2be7d0c`
- **Related issues:** #6 (authentication), #9 (discovery), #15 (export routes)
- PR A implements authentication and sessions. The dependency lock still needs
  regeneration in a network-enabled environment before review and merge.
  Start PR B from main only after the owner merges PR A.

## Recently completed

- Added the `0002_sessions` migration, transactional bootstrap and settings
  creation, Argon2id verification, and session expiry and rotation.
- Added deny-by-default auth, account forms, login and session CSRF,
  throttling, and explicitly trusted proxy support. No photo or admin routes
  ship in PR A.
- Documented first local login, cookie behavior, timeouts and proxy setup.
  ADR-0015 proposes signed double-submit protection for login.

## Tests executed (Codex sandbox, Python 3.13.5)

| Command | Result |
|---|---|
| `uv add argon2-cffi jinja2 python-multipart` | PyPI DNS lookup failed. Declared runtime dependencies with `uv add --frozen`. |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 42 files already formatted |
| `uv run mypy` | Exit 1, five errors from unavailable Argon2 and Jinja2 imports and their inferred types |
| `timeout 15s uv run pytest` | Exit 2, three collection errors caused by missing Argon2 |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | Same three collection errors |
| `uv run pytest tests/integration/test_database.py tests/security/test_database_storage.py tests/unit/test_config.py tests/unit/test_immich.py tests/security/test_no_telemetry.py` | 117 passed in 2.59s |
| `uv run bandit -r app` | No issues identified |
| `timeout 20s uv run pip-audit --strict` | Exit 1 because sandbox DNS could not resolve PyPI |

Used the previous cached environment with `UV_NO_SYNC=1`. The auth integration
tests use HTTPX ASGITransport and the FastAPI lifespan directly. In the sandbox,
they run the actual worker functions inline when socketpair wakeups are unavailable. Use the
documented filter above for the existing TestClient cases. Run the full suite and
the audit after generating the lock. The Docker and Compose jobs also need the
new frozen lock.

## Open concerns

- Keep the default deployment loopback-only through the first password change.
  Remote access before that can let someone claim the default account.
- PR B adds admin user management, the bootstrap warning banner, last-admin
  protection, and the remaining recovery documentation. Issue #6 stays open.
- #6/#15 must remove users’ export files and the associated job rows before
  deleting those users. #15 verifies export-job ownership at the route level.
- #9 must independently compare the live `/users/me` UUID with the saved
  instance row. Refuse on missing or mismatched identity or verification error.
  The startup report is diagnostic only.

## Recommended next task

Claude Code regenerates `uv.lock` and runs the complete checks for PR A. After
independent review and owner merge, branch `feat/6-user-management` from main.

## Files currently being modified

None. PR A is awaiting dependency lock regeneration and review.
