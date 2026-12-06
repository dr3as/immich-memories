# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-06
- **Last agent:** Codex
- **Active milestone:** v0.1.0 – Foundation
- **Current branch:** `feat/4-immich-client`
- **Related issues:** #4 (read-only Immich client), #5 (connection test),
  #6 (auth and first-login setup), #9 (discovery)
- PR #25 was merged into `main` at `2109003`. [PR #27][pr27] is open on this
  branch with the five Claude Code review findings addressed.

## Recently completed

- Implemented the allowlisted, read-only async Immich client and strict response
  models in `app/services/immich.py`. It has public ping and version calls,
  verified TLS with optional CA, per-client concurrency and time limits,
  restricted retries, and bounded media reads.
- Added synthetic response fixtures for 3.2.0 and 3.4.2 plus unit and security
  regression tests. All HTTP in the tests uses MockTransport.
- Made HTTPX a runtime dependency without changing its locked version. Documented
  the download size setting and proposed ADR-0012 for bounded complete media
  responses. Existing owner decisions remain in [DECISIONS.md](DECISIONS.md).

- Addressed the PR #27 review: retry transient transport errors, allow five
  minutes per media attempt, refresh the version cache after 60 seconds, require
  an explicit `edited` argument, and reject empty or reversed search windows.

## Tests actually executed (Codex sandbox, Python 3.13.5)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 29 files already formatted |
| `uv run mypy` | Success: no issues found in 13 source files |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | 101 passed, 5 deselected, 1 warning in 2.14s |
| `uv run bandit -r app` | No issues identified |

The sandbox denies Unix socketpair sends with `PermissionError`. This blocks
asyncio's cross-thread wakeup in Starlette TestClient's AnyIO portal. The `-k`
fallback above excludes the five TestClient cases. The suite also reports
Starlette's existing HTTPX TestClient deprecation. Claude Code ran the unfiltered
suite and `uv run pip-audit --strict` on the prior head `7f790ee`, with 97 tests
passing and no known vulnerabilities reported. CI runs both checks on the
updated head.

## Outstanding security concerns and limitations

- The app still only exposes `/healthz`. No photo-related routes may be added until
  #6 lands with its password-change-only first session. First login and password
  change must happen locally before enabling remote access.
- #5 will present version, connection, permission and plain-HTTP warnings. Plain
  HTTP remains allowed for LAN servers, with the residual risk in the threat model.
- Media results are held in bounded memory for each request. Callers must limit
  how many completed results they keep. Live Immich verification remains #22.
- Role/shared-data assumptions remain in ADR-0006. The owner also decides whether
  to accept ADR-0001–0004, ADR-0008 and proposed ADR-0012. Database migrations are #7.

## Recommended next task

Review the issue #4 PR and its CI. After the owner merges it, implement #5 using
the client, and continue #7/#6 before exposing photo routes. Discovery stays in #9.

## Files currently being modified

None. PR #27 is ready for re-review.

[pr27]: https://github.com/dr3as/immich-memories/pull/27
