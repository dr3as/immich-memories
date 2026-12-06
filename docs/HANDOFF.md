# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Date:** 2026-12-06
- **Last agent:** Claude Code (Claude Opus 5.5)
- **Active milestone:** v0.1.0 – Foundation
- **Current branch:** `chore/project-foundation`
- **Pull request:** #25 "Project foundation: docs, dev environment, CI and backlog"
  (open, awaiting review by Codex and the owner; not merged)
- **Related issues:** closes #1, #2; partially addresses #3 and #18

## Recently completed

- Specification review → PROJECT_PLAN.md Appendix A.
- Immich API verified against the v3.4.2 OpenAPI spec and server source (not a live
  server) → `docs/IMMICH_API.md`.
- Documentation set: architecture, threat model, decisions (ADR-0001…0008), roadmap,
  configuration, development, AGENTS.md / CLAUDE.md, SECURITY.md, CONTRIBUTING.md.
- Minimal app: `app/config.py` (validated settings, Docker secrets),
  `app/main.py` (security headers, `/healthz`, API docs disabled).
- Dockerfile, compose.yaml, CI + security workflows, Dependabot, templates.
- Labels, six milestones and issues #1–#24 created on GitHub.

## Tests actually executed (locally, Raspberry Pi 5 / arm64, Python 3.13.5)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | All files formatted |
| `uv run mypy` | Success: no issues (strict) |
| `uv run pytest` | 26 passed, 1 warning (Starlette deprecation of `httpx` in TestClient) |
| `uv run bandit -r app` | No issues |
| `uv run pip-audit --strict` | No known vulnerabilities |

**Not executed locally:** Docker build, container smoke test, Gitleaks and Trivy
(Docker is not installed on the dev machine). They run in CI on PR #25. The first
CI run failed Trivy on 7 fixable HIGH Debian CVEs (openssl, zstd) in the pinned
base image, plus 5 HIGH in pip's vendored libraries; fixed by `apt-get upgrade`
and removing pip from the runtime stage. After the fixes all five CI checks pass
(lint/types/tests, Docker build + smoke test, Gitleaks, pip-audit + Bandit,
Trivy + SBOM).

## Known failures / warnings

- `opentelemetry-api` is a runtime dependency of FastAPI 0.165. It is inert without
  an SDK; a security test guards against telemetry backends being installed.
- Starlette warns that using `httpx` with `starlette.testclient` is deprecated.
  Harmless for now; revisit when choosing the HTTP client in #4.

## Outstanding security concerns

- Authentication (#6) does not exist yet. The app currently exposes only `/healthz`,
  but **no photo-related route may be added before #6 is merged**.
- `IMMICH_MEMORIES_IMMICH_CA_BUNDLE` is parsed but not used until the client (#4).
- Plain-HTTP Immich on a LAN is allowed (with a warning planned); residual risk
  documented in the threat model.

## Owner decisions (2026-12-06)

| Decision | Record |
|---|---|
| Minimum Immich version 3.2.0 | ADR-0005 (accepted) |
| Local accounts, default `admin`/`admin` (changeable), users can be created | ADR-0006 (accepted) |
| Partner-shared photos included | ADR-0009 |
| User chooses edited or original (default edited) | ADR-0010 |
| User chooses which metadata to keep in Settings (default none) | ADR-0011 |

## Still open

| Item | Where |
|---|---|
| Force password change at first login? (recommended) | ADR-0006 |
| Assumed roles/shared data model for users | ADR-0006 "Assumptions" |
| Alembic vs. minimal migration runner | ADR-0007 (decide in #7) |
| Accept ADR-0001…0004, 0008 | DECISIONS.md |

## Recommended next task

1. **Codex:** review PR #25 (especially `docs/IMMICH_API.md`, the threat model and
   workflow pinning) and comment; do not merge.
2. After merge: **#4 Read-only Immich API client** on `feat/4-immich-client`, followed
   by #7, #5 and #6.

## Files currently being modified

None after PR #25 is opened.
