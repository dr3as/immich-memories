# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Branch:** `test/11-playwright-e2e` from `main` at `2504d49`
- **Issue #11, PR 2:** PR #38 is merged. The Chromium test exercises
  sign-in, the forced password change, people selection, discovery, review
  paging, selection, search filters, shuffle, previews, mobile overflow,
  console errors, CSP violations and sign-out.
- Two local Uvicorn servers provide the real app and a fake Immich with 130
  synthetic assets. The real startup connection check provisions the saved
  identity and reports the loopback HTTP warning.
- CI installs Chromium and retains traces for failures. The default pytest run
  deselects the e2e marker.

## Tests executed (Codex sandbox, Python 3.13.5)

- `timeout 75s bash -c 'uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest && uv run bandit -r app'`
  → All checks passed! 56 files already formatted. Success: no issues found in
  40 source files. Pytest collected 238 items, deselected the e2e test and
  timed out in existing `tests/unit/test_main.py` TestClient cases (exit 124).
- `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled' && uv run bandit -r app`
  → 232 passed, 6 deselected, 1 warning in 52.69s. Bandit: No issues identified.
- `uv run pytest -m e2e --collect-only -q`
  → 1/238 tests collected (237 deselected) in 1.42s.
- `uv run pytest -m e2e -q`
  → 1 skipped, 237 deselected, 1 warning in 0.78s. Skip reason:
  Install the pytest-playwright dev dependency.
- An in-process ASGI smoke check against the real Immich client validated two
  people, 65 + 65 search assets and both PNG endpoints. CI YAML parsed and
  the lockfile version-reading step compiled.

Used cached locked packages with `UV_NO_SYNC=1`. The sandbox denies TCP socket
creation and socketpair sends. The fallback filter also skips five existing
TestClient cases. The warning is the existing Starlette TestClient deprecation.

## Open concerns

- Claude Code owns `uv.lock` regeneration and the actual Chromium run. This
  branch declares `pytest-playwright` only in the development dependency group.
- The test verifies the clock-driven month default, then chooses December
  explicitly so the same synthetic data works year-round.
- #22 owns live Immich verification of partner visibility and face matching.

## Recommended next task

Regenerate `uv.lock` on this branch, install Chromium and run
`uv run pytest -m e2e --tracing retain-on-failure` on a host that permits
local TCP servers. Review CI before merge.

## Files currently being modified

Ready for Claude Code's lockfile and browser verification. This branch
changes the browser harness, pytest and CI configuration, and docs.

## Files currently being modified

Codex is implementing the owner-approved MVP export batch on
`feat/mvp-export`, including review exclusions, imaging, profiles and
settings, export job persistence and lifecycle, and installation docs.
