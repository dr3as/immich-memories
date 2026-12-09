# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- `feat/mvp-export` starts from `main` at `4fb717b`. The owner approved
  one PR with five commits, for #12, #13, #14, #15 and #23 in that order.
- Per-user exclusions support restore. Export profiles and EXIF preferences
  are per user. The ZIP worker snapshots both at export start.
- Migration r0005 adds export progress. Owner-scoped ZIPs are stored
  privately, expire after 24 hours and are removed during user deletion.
- The README quick start covers the initial loopback sign-in, including the
  Compose bridge address caveat in CONFIGURATION.md.

## Password form follow-up (#41)

Account password changes and administrator temporary passwords now require
confirmation. Restricted sessions explain which current password to enter.

## Tests executed (Codex sandbox, Python 3.13.5)

- `timeout 75s bash -c 'uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest && uv run bandit -r app'`
  → All checks passed! 64 files already formatted. Success: no issues found
  in 48 source files. Pytest collected 248 items and timed out in the existing
  TestClient cases in `tests/unit/test_main.py` (exit 124).
- `uv run pytest -k 'not healthz and not security_headers and not api_docs_disabled' && uv run bandit -r app`
  → 242 passed, 6 deselected, 1 warning in 64.07s. Bandit: No issues identified.
- `uv run pytest -q tests/unit/test_imaging.py` → 5 passed in 0.11s.

Used the cached environment with `UV_NO_SYNC=1` and system Pillow 11.1.0 on
`PYTHONPATH`. The sandbox denies socketpair sends. The filtered run excludes
five TestClient cases and the default-deselected Chromium test. The warning
is the existing Starlette TestClient deprecation.

## Security coverage (Refs #19)

The threat model now points to existing checks and lists uncovered controls.
The integration suite checks CSRF on review and export POST routes, validates
download IDs and ownership once a ZIP exists, and checks credential redaction
in application errors and logs. Cancellation coverage lives with #20.

## Open concerns

- Claude Code owns `uv.lock` regeneration and native HEIC/HEIF verification.
  Pillow and pillow-heif are declared in pyproject.toml. The system Pillow
  was used for the local JPEG, PNG, ICC-path and metadata coverage.
- The MVP converts one image at a time with `asyncio.to_thread`. Decoder
  subprocess isolation, user cancellation and export history UI remain
  follow-ups. Review the per-image and per-archive limits for smaller hosts.
- #22 tracks live Immich partner visibility and face matching.

## Recommended next task

Regenerate the lockfile, run the suite and build the Docker image with both
imaging dependencies. Then verify HEIC export and the Compose quick start.

## Files currently being modified

Ready for review. This batch changed exclusions, imaging, profiles and
settings, migration r0005, the job lifecycle, review and export templates,
tests, Compose settings and documentation.

## Burst reduction and gallery navigation (Refs #16)

This branch changes the discovery result and review view interfaces in
`app/services/discovery.py`, `app/services/immich.py` and `app/services/review.py`.

Discovery keeps one result per Immich stack or duplicate group. Captures
within the chosen interval of a moment's first photo form that moment, so a
steady series is split into fixed windows rather than one long chain. It defaults to five
minutes, and the other photos in each moment stay in the review as deselected.
Existing review rows store these selections and capture years. There is no
migration or change to the Immich operation allowlist.

The gallery defaults to 120 photos per page and saves the current page before
applying view changes or navigating by year. Perceptual hashing is deferred
and #16 stays open.

## Export cancellation and retention (Refs #20)

The export progress page lets owners cancel queued or running jobs. The
worker checks the persisted status between images. Cancellation removes both
archive paths and uses the existing cancelled status. Exports retain their
24-hour expiry and are swept every 30 minutes with the other expired data and before queueing a job.

## Gallery and export failures (Refs #46)

This branch changes the gallery tile, default export profile and export schema.

Thumbnails keep their aspect ratio and the tile selects the photo. The preview
link opens separately. The new default is 2560×1440 Fit. Migration r0006 stores
asset UUIDs and fixed failure categories with each export. The export page and
warning logs use those categories.

`uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest`
passed with 67 files formatted, 51 source files type checked, 264 tests passed in 76.23 seconds,
one Chromium test deselected and one Starlette deprecation warning. The run
used the cached environment and a local TestClient wakeup fixture.

## Saved searches (Refs #47)

This branch changes the review service, review and export routes, and database
schema. It builds on the gallery and export-failure changes in #46.

Saved searches keep their original query, results and selections. Opening
one uses its explicit owner-scoped run ID. At 50 searches per user a new
search replaces the oldest one without a custom name. If all 50 are named,
the form asks the user to delete one. Rename and delete require CSRF.

Migration r0007 preserves existing runs and their items. The moment interval
is shown as unrecorded for those runs, and older exports have no recorded
source run. New exports retain their source UUID after the search is deleted.
Their ZIP and failure details remain available until the existing export expiry.

`uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest`
passed with 68 files formatted, 52 source files type checked, 267 tests
passed in 58.58 seconds, one Chromium test deselected and one Starlette
deprecation warning. The run used the cached environment and a local
TestClient wakeup fixture.

## Refresh saved searches (Refs #50)

This branch changes the saved-search review service, its discovery-based
refresh, and the review form. It uses the existing export snapshot.

Refresh reruns the saved query on demand. It keeps choices for matching photos
and keeps an existing representative when a new stack or duplicate member
would otherwise replace it. New photos enter deselected if their moment
already has a selection. A complete refresh removes missing results and
reports the number added and removed. If discovery reaches a limit, the
saved results are kept because an incomplete response cannot confirm removals.
Older searches with no recorded moment interval use the five-minute default
when refreshed. Running exports keep their original snapshot.

`uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest`
passed with 68 files formatted, 52 source files type checked, 270 tests
passed in 61.87 seconds, one Chromium test deselected and one Starlette
TestClient deprecation warning. The run used the cached environment and a
local TestClient wakeup fixture.

## Saved-search deletion and export failure text (Refs #52)

This branch adds a saved-search lookup for the confirmation page and maps
export failure codes to sentences in the export view.

Deleting a saved search now opens an owner-scoped confirmation page. The
Delete button posts with CSRF protection and Cancel returns to the review.
The export page uses plain sentences for all persisted failure categories.
The migration, stored codes, warning logs and CSP are unchanged.

`uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest`
passed with 68 files formatted, 52 source files type checked, 271 tests
passed in 60.78 seconds, one Chromium test deselected and one Starlette
TestClient deprecation warning. The run used cached dependencies and a local
TestClient wakeup fixture.
