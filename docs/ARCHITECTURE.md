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
| People | `app/services/people.py`, `app/core/people_web.py` | List visible people, persist per-user choices and proxy authenticated raster thumbnails |
| Discovery | `app/services/discovery.py` | Verify Immich identity, build widened month windows, filter cursor results with configurable result and derived scan/page limits, and apply per-user exclusions |
| Review | `app/services/review.py`, `app/core/review_web.py` | Persist one expiring run per user, render bounded pages and previews, and proxy only assets in the active run |
| Exclusions | `app/services/exclusions.py` | Permanent exclusions keyed by user ID and asset UUID |
| Duplicates | `app/services/duplicates.py` | Checksum grouping, perceptual hashes of thumbnails, similarity suggestions |
| Image processing | `app/services/image_processor.py` | Decode with limits, orient, convert to sRGB, resize (fit/fill/blur), baseline JPEG |
| Export | `app/services/export.py` | Job manager, per-job directory, ZIP writer, progress, cancel, retention |
| Persistence | `app/database/` | SQLAlchemy Core, SQLite connection policy and startup migrations (**implemented**) |

Modules are created when they get real code (no empty placeholders).

## Search and review

Submitting `/search` uses the authenticated user's saved people and existing
discovery limits. The resulting SQLite review run is the source for gallery
pages, filters, sort order and selection. Both capture date sorts use the
recorded wall time. Random sort hashes each asset ID with the stored run
seed. The seed persists across pages and changes on an explicit shuffle.

The gallery shows 60 items per page. Page saves apply to the rendered slice
after checking its run, sort and filter against the current data. Review
runs expire after 24 hours and are removed during startup and session
cleanup. Photo previews are fetched through the existing Immich client only when
the authenticated user's current run contains the asset.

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
  `immich-memories.db` (SQLite, WAL mode), `backups/` (pre-upgrade copies),
  `exports/<job-uuid>.zip`,
  `tmp/<job-uuid>/` (deleted on completion, failure, cancellation and at startup).

## Immich client lifecycle

Each configured FastAPI worker creates one Immich client in its lifespan.
The startup check and routes use that client, and shutdown closes its HTTP
pool. Dependencies supply it to routes, including on test overrides.
The client shares its four request slots and 60-second version cache.
Discovery, people and thumbnail requests also share a 60-second successful
identity check per client and database. Concurrent callers share one refresh
and its result, including failures. A later request retries after a failed
refresh. Cancelling a request leaves the shared refresh running for other
waiters. Shutdown cancels outstanding refreshes before closing the client.

## Data model

| Table | Key columns |
|---|---|
| `instance` | Shared singleton with server user UUID and last seen version |
| `settings` | One row per user with typed metadata flags (capture date/time, camera, GPS) and the edited-source default |
| `exclusions` | User ID and asset UUID, UTC creation time and optional reason |
| `export_profiles` | User ID, name unique within that user, dimensions, JPEG quality, resize mode, background, maximum photos, ordering and edited/original choice |
| `export_jobs` | Job UUID, owner FK, status, UTC timestamps, snapshot of export choices and output basename |
| `asset_hashes` | Shared cache of asset UUID, Immich checksum, perceptual hash and UTC computation time |
| `sessions` | Hashed session ID, user FK, expiry timestamps, CSRF token and password-change restriction |
| `users` | ID, display username, unique normalized username key, password hash, role, password-change flag and UTC timestamps |

Settings, exclusions, profiles and jobs are scoped to their owner (ADR-0006).
The settings, exclusions and profiles are deleted with that user. Export jobs
block user deletion until job files and rows have been removed. Authentication and sessions are implemented in #6 PR A. User management follows in PR B, and feature queries must be scoped to their owner. Settings outside the initial
typed columns are added with the features that use them. The instance row and export snapshots hold no connection secrets.

## Technology choices vs. specification

All proposed technologies in PROJECT_PLAN §6 are accepted so far. Deviations and
additions:

| Item | Choice | Reason |
|---|---|---|
| Package/lock management | **uv** + `uv.lock` | Fast, reproducible, hash-pinned lock file; Dependabot supports it |
| SAST | **Bandit** | Python-native, no external service; Ruff's `S` rules as first line |
| Dependency audit | **pip-audit** | Checks the installed (locked) dependencies against known advisories in CI |
| Migrations | Alembic + SQLAlchemy 2.x (ADR-0007, accepted) | Versioned batch migrations, schema comparison and a synchronous Core engine using stdlib sqlite3 |
| Python | 3.13 | Current stable with Debian trixie base image |
