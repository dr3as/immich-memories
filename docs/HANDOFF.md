# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-07
- **Last agent:** Codex
- **Current branch:** `feat/8-people-selection` from `main` at `225f3b7`
- **Related issues:** #8 (people), #9 (discovery), #10 (result caps),
  #11 (gallery), #12 (exclusions), #22 (live Immich verification).
- PR #33 is merged. This branch adds authenticated people selection,
  migration r0003 and an authenticated raster thumbnail proxy. Discovery
  and people access share the live Immich account check.
- People preferences are per user. Reads report stale IDs without changing
  the database. A save prunes confirmed stale IDs and keeps saved choices
  outside a truncated list or the current unnamed filter (ADR-0018).

## Tests executed (Codex sandbox, Python 3.13.5)

The requested chain ran under a 55-second timeout. The full suite collected
218 items and reached the existing TestClient cases in
`tests/unit/test_main.py` before timing out (124). The shell did not reach
Bandit in that chain. The documented filter and a separate Bandit run produced:

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed! |
| `uv run ruff format --check .` | 51 files already formatted |
| `uv run mypy` | Success: no issues found in 35 source files |
| `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'` | 213 passed, 5 deselected, 1 warning in 48.02s |
| `uv run pytest -q tests/integration/test_auth.py -k 'people or thumbnail'` | 4 passed, 35 deselected in 10.52s |
| `uv run bandit -r app` | No issues identified. |

Used the cached locked environment with `UV_NO_SYNC=1`. The sandbox blocks
socketpair sends. The filter skips five existing TestClient cases. People
and proxy tests use HTTPX ASGITransport and MockTransport. The warning is the
existing Starlette TestClient deprecation.

## Open concerns

- The people directory stops after 2,000 scanned entries. The preference
  screen reports that the list is partial when this happens.
- #10 owns configurable discovery result limits and the UI message for
  `DiscoveryResult.truncated`. Discovery can stop below 2,000 kept results
  if it reaches 25,000 inspected rows or 100 pages.
- #22 must verify the linked-face rule and the timeline setting on live
  partner assets. Fixtures verify that discovery keeps what Immich returns.
- Immich identity checks establish account continuity. A cloned server with
  the same account UUID can still match the saved record (ADR-0014).
- Keep deployment loopback-only through the initial admin password change.
  Future Playwright coverage should exercise login, administrator forms and
  people selection.
- #15 must verify that users can only access their own export jobs and remove
  users' export files and job records before deleting those users.

## Recommended next task

Pick up #10 for configurable discovery limits, then wire the saved people
preference into the discovery and gallery flow when those routes are added.

## Files currently being modified

Ready for review. Migration r0003 and selected-people metadata are complete.
This branch also changes the Immich thumbnail wrapper, shared identity
check, people service and routes, templates, tests and documentation.
