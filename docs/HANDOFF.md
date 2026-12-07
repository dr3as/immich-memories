# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Branch:** `feat/10-result-cap` from `main` at `91db75d`
- **Issue #10:** Discovery now has a configurable result cap, bounded scan
  and page budgets, and a typed stop reason. The result retains the derived
  `truncated` property. Issue #11 can render `discovery_limit_message`.

## Tests executed (Codex sandbox, Python 3.13.5)

- `uv run ruff check .` → All checks passed!
- `uv run ruff format --check .` → 51 files already formatted
- `uv run mypy` → Success: no issues found in 35 source files
- `timeout 65s bash -c 'uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest && uv run bandit -r app'`
  → 227 collected. The full suite timed out in `tests/unit/test_main.py`
  (exit 124) before the chain reached Bandit.
- `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled'`
  → 222 passed, 5 deselected, 1 warning in 61.63s
- `uv run bandit -r app` → No issues identified.

The sandbox blocks socketpair sends. The filter skips five existing TestClient
cases. The warning is the existing Starlette TestClient deprecation. Used the
cached locked environment with `UV_NO_SYNC=1`.

## Open concerns

- The people directory stops after 2,000 scanned entries. The preference
  screen reports that the list is partial when this happens.
- #11 owns rendering the limit message and wiring saved people into discovery.
  Scan and page stops can leave result slots unfilled.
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

Wire saved people preferences and `discovery_limit_message` into the gallery
flow in #11.

## Files currently being modified

Ready for review. This branch changes Settings, discovery, config and
discovery tests, and the relevant docs.
