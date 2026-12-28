# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status (2026-12-28)

- `main` includes #65 and the December Dependabot updates. The owner runs
  `main` in Docker as a private test deployment.
- `main` is protected. Merges need all six CI checks to pass: lint/types/tests,
  Playwright, Docker build, Gitleaks, dependency audit/SAST and Trivy. The rule
  also applies to admins. Force pushes and branch deletion are blocked. No
  review approval is required. Every change must go through a PR.
- The database is at migration `0008_export_size` (#17).

## What the app does now

- **Discovery and review.** Each Immich stack or duplicate group yields one
  result. Captures within the chosen interval of a moment's first photo form
  that moment: Off, 1, 5 (the default) or 15 minutes. One photo per moment is
  selected, and the others stay visible as deselected. The gallery shows 60,
  120 (the default) or 240 photos per page and has a year bar with
  previous/next year. Thumbnails keep their aspect ratio. Clicking a tile
  toggles its selection, and the preview opens from a separate link.
- **Saved searches (#47, #50, #52).** A user can have many review runs, and
  they never expire. They are listed at `/searches`, where the user can rename
  them. Deletion goes through a confirmation page. Each user can keep 50
  searches. A new search replaces the oldest unnamed one, and if all 50 are
  named the search is refused. Every route uses an explicit run ID scoped to
  its owner.
- **Refresh (#50).** Refresh re-runs a search's stored query and merges the
  result. Existing photos keep their choices. New photos are deselected if
  their moment already has a selection. Photos that no longer match are
  removed. If discovery hits a limit, the refresh is refused and the search is
  left unchanged.
- **Exports.** The default profile is 2560×1440 Fit, and 1920×1080 is a
  preset. Exports never upscale. Each export records its source run ID, and
  the export snapshots its asset list at start. Owners can cancel queued or
  running jobs. ZIPs expire after 24 hours and are swept every 30 minutes.
  `/exports` lists earlier exports until the owner deletes them (#17). The job
  page shows a progress bar and an estimated size, and still updates by
  reloading the page; HTMX was skipped by owner decision.
  Per-asset failures are stored as an asset ID plus a fixed category (r0006).
  They are shown as plain text with a preview link and logged at WARNING.
- **Accounts.** Password changes and admin temporary passwords need a
  confirmation field. Restricted first-login sessions explain which current
  password to enter.
- **Security coverage (#19).** THREAT_MODEL.md maps the controls to their
  tests.

## Open issues

- #21: large-library and performance testing.
- #22: supported Immich versions, partner visibility and face matching.
- #18: CI/CD. Still missing: a release workflow (multi-arch GHCR images on
  tags, with the SBOM attached) and a check of action pinning and Dependabot.
  Branch protection is done. Only needed for a public release.
- #24: public v1.0.0 release.

## Open concerns

- pip-audit ignores CVE-2026-137940 (Pillow `ImageMath` crash, not reachable in
  the app) in `security.yml`, because no fixed release exists yet. Review by
  2027-01-28. Remove the ignore when a fixed Pillow is locked.
- HEIC/HEIF export in the container image is not verified. HEIC is a
  suspected cause of `decode_failed`. Check the failure categories after real
  exports.
- One image is converted at a time with `asyncio.to_thread`, and decoders are
  not isolated in a subprocess. Review the per-image and per-archive limits
  for smaller hosts.
- A search that hit the result cap cannot be refreshed. A refresh is refused
  whenever discovery is truncated.

## Recommended next task

The owner tests the deployed build and reports findings. Without findings,
pick #21. Codex has no PyPI access, so regenerate `uv.lock` with
`uv lock` when a PR adds dependencies.

## Files currently being modified

None.
