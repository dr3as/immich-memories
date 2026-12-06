# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-06
- **Last agent:** Claude Code (Claude Opus 5.5)
- **Active milestone:** v0.1.0 – Foundation
- **Current branch:** `chore/project-foundation`
- **Pull request:** #25 "Project foundation: docs, dev environment, CI and backlog"
  (open; two Codex review rounds, all findings addressed; awaiting owner merge)
- **Related issues:** closes #1, #2; partially addresses #3 and #18

## Recently completed

- Initial foundation (docs, minimal app, container, CI, issues #1–#24).
- Owner decisions recorded (ADR-0005, 0006 incl. forced password change, 0009,
  0010, 0011).
- Codex review of PR #25 (11 findings) addressed:
  1. `featureLevel` documented as version-dependent (absent in 3.2.x–3.3.x).
  2. Locked-asset behaviour corrected (`applyLockedVisibilityPolicy`).
  3. Partner search constraints documented (timeline-enabled partners, face match).
  4. Gallery uses `thumbnail`/`preview` only; `fullsize` may redirect.
  5. First login local only; password-change-only first session (ADR-0006, #6).
  6. Settings validated at app creation (`create_app` → `load_settings`); uvicorn
     runs with `--factory`; Compose smoke test with a synthetic secret in CI.
  7. `load_settings()` raises a sanitized, unchained `ConfigError`; bounded,
     regular-file-only, UTF-8 secret reads.
  8. URL port/userinfo/control-character validation; same key rules for env and
     file.
  9. ADR-0011 applied to PROJECT_PLAN §5, architecture and threat model; export
     jobs snapshot settings.
  10. Trivy advisory report including unfixed HIGH/CRITICAL (job summary +
      artifact); publishing marked as planned.
  11. API contract details (`assets.items`/`nextCursor`, optional fields, v4 UUIDs,
      year+month check, public routes without key).
- Codex re-review (findings A–F) addressed:
  - A: URL parser errors replaced by fixed messages (`urlsplit` echoed credentials);
    secret-file errors name the setting, not the path; only validator messages are
    rendered, other Pydantic errors become "invalid value (<type>)".
  - B: `?`, `#`, backslash and empty port rejected; IPv6 and path prefixes kept.
  - C: Trivy gate runs last so SBOM and advisory report are always uploaded.
  - D: required-but-nullable fields (`nextCursor`, `width`, `height`, …) documented;
    missing `nextCursor` is a schema error.
  - E: CI collects Compose logs (stdout+stderr) in a checked step, always cleans up,
    and bounds the invalid-config test with a timeout.
  - F: #4 and #9 bodies updated; first-login docs marked as planned.

## Tests actually executed (locally, Raspberry Pi 5 / arm64, Python 3.13.5)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | All files formatted |
| `uv run mypy` | Success: no issues (strict) |
| `uv run pytest` | 63 passed, 1 warning (Starlette deprecation of `httpx` in TestClient) |
| `uv run bandit -r app` | No issues |
| `uv run pip-audit --strict` | No known vulnerabilities |

Docker, Compose, Gitleaks and Trivy run only in CI (Docker is not installed on the
dev machine). See the checks on PR #25 for their current status.

## Known failures / warnings

- In Codex's sandbox, `tests/unit/test_main.py` hangs in Starlette's `TestClient`.
  Cause found by Codex: the sandbox denies Unix `socketpair` sends
  (`PermissionError`), which asyncio needs for cross-thread wake-ups in AnyIO's
  blocking portal. Environment-specific; passes locally and in CI. In that sandbox
  run `pytest -k 'not healthz and not security_headers and not api_docs_disabled'`.
- `opentelemetry-api` is a runtime dependency of FastAPI 0.165. It is inert without
  an SDK; a security test guards against telemetry backends being installed.
- Starlette warns that using `httpx` with `starlette.testclient` is deprecated.
  Harmless for now; revisit when choosing the HTTP client in #4.

## Outstanding security concerns

- Authentication (#6) does not exist yet. The app currently exposes only `/healthz`,
  and **no photo-related route may be added before #6 is merged**, including the
  password-change-only first session.
- `IMMICH_MEMORIES_IMMICH_CA_BUNDLE` is parsed but not used until the client (#4).
- Plain-HTTP Immich on a LAN is allowed (with a warning planned); residual risk
  documented in the threat model.

## Owner decisions (2026-12-06)

| Decision | Record |
|---|---|
| Minimum Immich version 3.2.0 | ADR-0005 |
| Local accounts, default `admin`/`admin`, forced password change at first login, users can be created | ADR-0006 |
| Partner-shared photos included | ADR-0009 |
| User chooses edited or original (default edited) | ADR-0010 |
| User chooses which metadata to keep in Settings (default none) | ADR-0011 |

## Still open

| Item | Where |
|---|---|
| Assumed roles/shared data model for users | ADR-0006 "Assumptions" |
| Alembic vs. minimal migration runner | ADR-0007 (decide in #7) |
| Accept ADR-0001…0004, 0008 | DECISIONS.md |

## Recommended next task

1. **Owner:** merge PR #25 if satisfied (optionally after a final Codex check of
   A–F).
2. After merge: **#4 Read-only Immich API client** on `feat/4-immich-client`
   (include a v3.2.0 version fixture without `featureLevel`), followed by #7, #5
   and #6.

## Files currently being modified

None after the review fixes are pushed.
