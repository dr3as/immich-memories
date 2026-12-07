# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-07
- **Last agent:** Codex
- **Current branch:** `feat/6-user-management` from `main` at `4e20949`
- **Related issues:** #6 (authentication), #8 (people), #9 (discovery),
  #15 (export routes)
- PR #31 is merged. This branch adds the admin router and forms, the default
  password banner and local admin recovery. No photo routes ship here.
- PR #32 review fixes clear the per-client/username throttle on successful
  verification, put sign-out on every authenticated page and restrict the
  login banner to effective loopback clients.

## Issue #6 acceptance criteria

- Met: SQLite accounts with Argon2id, first-start default admin, editable
  username and password, admin/user roles, account creation and deletion,
  transactional last-admin protection, persistent banner and startup warning.
- Met: password-change-only sessions, first local login documented, login
  throttling and constant-time comparisons, server-side rotating sessions
  with idle and absolute expiry and the specified cookie attributes.
- Met: CSRF across mutations with form and header support, deny-by-default
  routing with route inventory tests, explicit live admin role checks, and
  opt-in trusted proxies with configuration docs.
- Release order: the owner must merge authentication before any photo route.
- Deferred to #15: verify that users can only access their own export jobs.

## Tests executed (Codex sandbox, Python 3.13.5)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed! |
| `uv run ruff format --check .` | 45 files already formatted |
| `uv run mypy` | Success: no issues found in 29 source files |
| `timeout 45s uv run pytest` | Collected 195 items, reached `tests/unit/test_main.py`, then timed out (124) |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | 190 passed, 5 deselected, 1 warning in 33.21s |
| `uv run bandit -r app` | No issues identified. |

Used cached locked packages with `UV_NO_SYNC=1`. The documented filter skips
five existing TestClient tests because the sandbox denies socketpair send.
Auth integration tests use HTTPX ASGITransport with browser-like form headers,
running worker functions inline when cross-thread wakeups are unavailable.
Concurrency tests use two real threads and SQLite write transactions.
The filtered run emitted the existing Starlette TestClient deprecation warning.

Claude Code verified the earlier head `a86e66f` with 187 passing tests and clean
Ruff, format, mypy, Bandit and pip-audit. Its headless Firefox flow passed
banner, forced change, admin actions and recovery, with no secrets found in
logs. The recovery login passed in a fresh process after it hit the old
per-pair limit. See the [PR review](https://github.com/dr3as/immich-memories/pull/32#issuecomment-7478254706).

## Open concerns

- The browser run above predates the review fixes. When Playwright is
  introduced in `tests/e2e`, cover login, forced password change, admin form
  submissions and logout.
- Keep deployment loopback-only through the initial password change. Local
  recovery requires trusted host or container access.
- The global 60-attempt ceiling includes successful verifications. Sustained
  attempts can temporarily block legitimate logins and self-service account
  changes until the window resets.
- #15 must remove users’ export files and associated job rows before deleting
  those users, and verify export-job ownership at the route level.
- #9 must compare the live `/users/me` UUID with the saved instance row before
  searching. Refuse on missing or mismatched identity or verification error.
  The startup report is diagnostic only.

## Recommended next task

After owner merge, pick up #8 (people discovery), then #9 (historical discovery).

## Files currently being modified

Ready for re-review. The review patch updates the login throttle, shared
authentication templates, regression tests and docs.
