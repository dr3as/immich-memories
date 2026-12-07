# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-07
- **Last agent:** Codex
- **Current branch:** `feat/6-auth-core` from merged `main` at `2be7d0c`
- **Related issues:** #6 (authentication), #9 (discovery), #15 (export routes)
- PR #31 implements authentication and sessions. Claude Code regenerated the
  lock in `e506f31` and verified the Docker and Compose smoke tests on that head.
  Start PR B from main only after the owner merges PR A.

## Recently completed

- Added the `0002_sessions` migration, transactional bootstrap and settings
  creation, Argon2id verification, and session expiry and rotation.
- Added deny-by-default auth, account forms, login and session CSRF,
  throttling, and explicitly trusted proxy support. No photo or admin routes
  ship in PR A.
- Documented first local login, cookie behavior, timeouts and proxy setup.
  ADR-0015 proposes signed double-submit protection for login.
- Addressed review feedback with same-origin referrers, threaded authentication
  database work, throttled session activity writes and a one-time TLS-proxy
  diagnostic.

## Tests executed (Codex sandbox, Python 3.13.5)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 42 files already formatted |
| `uv run mypy` | Success: no issues found in 26 source files |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | 176 passed, 5 deselected, 1 warning in 14.55s |
| `uv run bandit -r app` | No issues identified |

Used the cached locked packages with `UV_NO_SYNC=1`. The documented filter
skips existing TestClient cases because of the sandbox socketpair restriction.
The auth integration tests use HTTPX ASGITransport, with worker functions run
inline when cross-thread wakeups are unavailable.

## Open concerns

- Keep the default deployment loopback-only through the first password change.
  Remote access before that can let someone claim the default account.
- PR B adds admin user management, the bootstrap warning banner, last-admin
  protection, and the remaining recovery documentation. Protect the admin
  router with an explicit role dependency in addition to the central
  `/admin` prefix guard. Issue #6 stays open.
- When the Playwright suite in `tests/e2e` is introduced, cover the real
  browser login, forced password change and logout sequence.
- The global 60-attempt login ceiling can temporarily block legitimate logins
  during a sustained attack. Attempts resume after the window resets.
- #6/#15 must remove users’ export files and the associated job rows before
  deleting those users. #15 verifies export-job ownership at the route level.
- #9 must independently compare the live `/users/me` UUID with the saved
  instance row. Refuse on missing or mismatched identity or verification error.
  The startup report is diagnostic only.

## Recommended next task

Re-review PR #31. After owner merge, branch `feat/6-user-management` from main.

## Files currently being modified

None. PR #31 is ready for re-review.
