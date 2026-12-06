# Architecture

Status: initial design (v0.1.0). Decisions referenced as ADR-NNNN are in
[DECISIONS.md](DECISIONS.md).

## Overview

Immich Memories is a **modular monolith**: one Python process (FastAPI + Uvicorn)
serving server-rendered HTML (Jinja2 + HTMX), backed by SQLite, running in one
container. Immich is the source of truth for photos and metadata; the application only
stores data it owns (settings, exclusions, profiles, export history, cached hashes).

```
 Browser ──HTTPS (via reverse proxy)──▶ Immich Memories container ──HTTPS/HTTP──▶ Immich server
  HTML/HTMX, same-origin only          │                                         (read-only,
                                       ├─ Web UI (Jinja2 + HTMX, static assets)    allowlisted
                                       ├─ Auth (sessions, CSRF, rate limiting)     operations)
                                       ├─ Services (discovery, selection,
                                       │   exclusions, duplicates, export)
                                       ├─ Immich client (only module that talks to Immich)
                                       ├─ Image worker (subprocess, resource-limited)
                                       └─ /data volume: SQLite DB, export ZIPs, job temp dirs
```

## Components

| Component | Module (planned) | Responsibility |
|---|---|---|
| Configuration | `app/config.py` | Environment + Docker secrets, validation, secret handling (**implemented**) |
| App factory | `app/main.py` | FastAPI app, security headers, health check (**implemented**) |
| Web UI | `app/templates/`, `app/static/`, `app/api/` | Server-rendered pages and HTMX fragments; all assets self-hosted |
| Auth | `app/core/auth.py` | Local user accounts (admin/user roles), sessions, CSRF, login rate limiting (ADR-0006) |
| Immich client | `app/services/immich.py` | HTTPX client, operation allowlist, retries, response models, version check |
| Discovery | `app/services/search.py` | Build month/year/person queries, paginate, local-month filtering, dedup by ID |
| Selection | `app/services/selection.py` | Per-session selection state (server-side, keyed by search session) |
| Exclusions | `app/services/exclusions.py` | Permanent exclusions keyed by (instance id, asset id) |
| Duplicates | `app/services/duplicates.py` | Checksum grouping, perceptual hashes of thumbnails, similarity suggestions |
| Image processing | `app/services/image_processor.py` | Decode with limits, orient, convert to sRGB, resize (fit/fill/blur), baseline JPEG |
| Export | `app/services/export.py` | Job manager, per-job directory, ZIP writer, progress, cancel, retention |
| Persistence | `app/database/` | SQLite access and migrations |

Modules are created when they get real code (no empty placeholders).

## Key design choices

- **No background infrastructure.** Export jobs run in-process with a bounded
  `asyncio` task queue; CPU-heavy image work runs in a `ProcessPoolExecutor` with
  per-worker memory/CPU limits (ADR-0003). No Redis/Celery.
- **Server-side state.** Selection state lives on the server, so the browser never
  submits arbitrary asset URLs or file paths, only opaque IDs that are validated.
- **Immich client is the only egress.** All outbound HTTP goes through one HTTPX client
  bound to the configured base URL with redirects disabled (ADR-0002).
- **No persistent photo cache.** Thumbnails are streamed through. Only perceptual
  hashes and checksums are cached, keyed by asset ID + checksum.
- **Data layout on `/data`:**
  `immich-memories.db` (SQLite, WAL mode), `exports/<job-uuid>.zip`,
  `tmp/<job-uuid>/` (deleted on completion, failure, cancellation and at startup).

## Data model (initial sketch)

| Table | Key columns |
|---|---|
| `instance` | `id`, `immich_url`, `immich_user_id` (identity used for exclusions) |
| `settings` | `key`, `value` (non-secret preferences only, including metadata preservation categories, ADR-0011) |
| `exclusion` | `instance_id`, `asset_id`, `created_at`, optional `note` |
| `export_profile` | name, width, height, quality, resize mode, background, max photos, random order, edited/original (ADR-0010) |
| `export_job` | `id` (UUID), owner user, status, created/finished, counts, size, expiry, error summary, **snapshot** of profile and metadata settings used (so later settings changes do not affect a running or finished export) |
| `asset_hash` | `instance_id`, `asset_id`, `checksum`, `phash` |
| `user` | username, password hash (Argon2id), role (admin/user), `must_change_password` flag |

## Technology choices vs. specification

All proposed technologies in PROJECT_PLAN §6 are accepted so far. Deviations and
additions:

| Item | Choice | Reason |
|---|---|---|
| Package/lock management | **uv** + `uv.lock` | Fast, reproducible, hash-pinned lock file; Dependabot supports it |
| SAST | **Bandit** | Python-native, no external service; Ruff's `S` rules as first line |
| Dependency audit | **pip-audit** | Checks the installed (locked) dependencies against known advisories in CI |
| Migrations | Alembic (proposed) | To be confirmed in issue #7; a minimal hand-written migration runner is the fallback if Alembic + SQLAlchemy is judged too heavy (ADR-0007, open) |
| Python | 3.13 | Current stable with Debian trixie base image |
