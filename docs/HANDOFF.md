# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-07
- **Last agent:** Codex
- **Current branch:** `feat/9-month-discovery` from `main` at `e77075c`
- **Related issues:** #8 (people), #9 (discovery), #10 (result caps),
  #11 (gallery), #12 (exclusions), #22 (live Immich verification).
- PRs #27–#32 are merged. This branch implements the #9 discovery service.
  The caller supplies the authenticated application user ID and person UUIDs.
  Discovery compares the live Immich account UUID with the saved instance
  UUID before searching. It does not use the startup connection report.
- A query uses one flat OR branch per year, then streams cursor pages.
  Results use capture wall time and retain partner-owned assets returned by
  Immich. Filtering applies the requesting user's permanent exclusions.

## Tests executed (Codex sandbox, Python 3.13.5)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed! |
| `uv run ruff format --check .` | 47 files already formatted |
| `uv run mypy` | Success: no issues found in 31 source files |
| `timeout 45s uv run pytest` | Collected 213 tests, reached `tests/unit/test_main.py`, then timed out (124) |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | 208 passed, 5 deselected, 1 warning in 38.64s |
| `uv run bandit -r app` | No issues identified. |
| `timeout 50s uv run pip-audit --strict` | Exit 1. Failed to resolve `pypi.org`. |

Used the cached locked environment with `UV_NO_SYNC=1`. The sandbox blocks
socketpair sends. The filter skips existing TestClient cases and retains the
18 discovery tests, using MockTransport and temporary SQLite databases. The
run emitted the existing Starlette TestClient deprecation warning.

## Open concerns

- #10 owns configurable result limits and the UI message for
  `DiscoveryResult.truncated`. A scan can stop below 2,000 kept results
  if it reaches 25,000 inspected rows or 100 pages.
- #22 must verify the linked-face rule and the timeline setting on live
  partner assets. Fixtures verify that discovery keeps what Immich returns.
- This search checks Immich account continuity. A cloned server with the same
  account UUID can still match the saved record (ADR-0014).
- Keep deployment loopback-only through the initial admin password change.
  Future Playwright coverage should exercise login, forced password change,
  admin forms and logout.
- #15 must verify that users can only access their own export jobs and remove
  users' export files and job records before deleting those users.

## Recommended next task

Pick up #8 (people selection), then #10 (configurable discovery result cap
and truncation message).

## Files currently being modified

Ready for review. This branch changed the new discovery service, the Immich
search filter and sort option, discovery integration tests, architecture,
API notes, ADRs, changelog and this handoff.
