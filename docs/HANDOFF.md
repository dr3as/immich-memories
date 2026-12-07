# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Branch:** `feat/11-review-gallery` from `main` at `a971e1e`
- **Issue #11, PR 1:** Search uses saved people, the shared Immich client
  and configurable discovery limits. Migration r0004 stores one review run
  per user. Review supports 60-photo pages, previews, selection, stable
  random order and filter counts without repeating discovery.
- Paging and Apply View save pending checkbox edits before navigating.
  Preview pages can select or deselect the current photo. The grid prompts
  users to save before opening a preview.
- A successful search replaces the user's previous run. Runs expire after
  24 hours. Startup and session cleanup remove expired rows.

## Tests executed (Codex sandbox, Python 3.13.5)

- `timeout 75s bash -c 'uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest && uv run bandit -r app'`
  → All checks passed! 54 files already formatted. Success: no issues found in
  38 source files. Pytest collected 237 items and timed out at the existing
  `tests/unit/test_main.py` TestClient cases (exit 124), before reaching Bandit.
- `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled' && uv run bandit -r app`
  → 232 passed, 5 deselected, 1 warning in 57.93s. Bandit: No issues identified.
- `uv run pytest -q tests/integration/test_auth.py -k 'review or preview or route_inventory'`
  → 5 passed, 43 deselected in 6.08s.

The sandbox blocks socketpair sends. The filter skips five existing TestClient
cases. The warning is the existing Starlette TestClient deprecation. Used the
cached locked environment with `UV_NO_SYNC=1`.

## Open concerns

- PR 2 supplies the Playwright coverage and CI job after the owner merges
  PR 1. Claude Code owns lockfile regeneration and the local browser run.
- Tabs share the user's active run. A new search replaces that run. Browser
  caching of an already-authorized thumbnail can last up to 300 seconds.
- The gallery follows the system theme. A manual theme preference is deferred.
- #22 owns live Immich verification of partner visibility and face matching.

## Recommended next task

After owner merge, branch `test/11-playwright-e2e` from updated main for PR 2.
That PR closes #11.

## Files currently being modified

Ready for review. Migration r0004 and review metadata are complete. This branch
also changes the search and gallery routes, review service, scoped media
handling, templates, CSS, integration tests and documentation.
