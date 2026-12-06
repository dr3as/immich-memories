# Architecture decisions

Lightweight ADR log. Each entry: context, alternatives, decision, rationale, security
implications, trade-offs, and when to reconsider. Status is one of **Proposed**,
**Accepted**, **Superseded**. Only the project owner moves an ADR to *Accepted*.

---

## ADR-0001 – Modular monolith with server-rendered UI

- **Status:** Proposed
- **Context:** Single maintainer, self-hosted on modest hardware, privacy rules forbid
  CDNs.
- **Alternatives:** SPA (React) + API; microservices; Django.
- **Decision:** One FastAPI process, Jinja2 + HTMX, self-hosted static assets.
- **Rationale:** No Node build chain, small attack surface, easy to run on a Raspberry
  Pi or NAS.
- **Security:** Strict CSP is achievable (no inline scripts); fewer moving parts.
- **Trade-offs:** Less rich client-side interactivity; HTMX must be vendored and
  updated manually.
- **Reconsider if:** UI needs exceed what HTMX can reasonably do.

## ADR-0002 – Read-only Immich client with operation allowlist

- **Status:** Proposed
- **Context:** Search uses `POST`; method-based "read-only" rules are insufficient.
- **Decision:** The client exposes typed methods only; each maps to an entry in a
  static allowlist of `(method, path template)`. A generic request function refuses
  anything not on the list before any I/O. Redirects are disabled. Base URL fixed at
  startup.
- **Security:** Prevents accidental writes and SSRF via the client; test suite
  asserts the allowlist matches `docs/IMMICH_API.md`.
- **Trade-offs:** Adding an endpoint requires a code + doc change (intended).
- **Reconsider if:** never, without owner approval.

## ADR-0003 – In-process jobs, image work in a resource-limited subprocess pool

- **Status:** Proposed
- **Alternatives:** Celery/RQ + Redis; threads only.
- **Decision:** `asyncio` job manager with a concurrency limit; Pillow work in a
  `ProcessPoolExecutor` whose workers set `RLIMIT_AS` and `RLIMIT_CPU`.
- **Rationale:** Isolation against decoder crashes and bombs without extra services.
- **Trade-offs:** Jobs are lost on restart (marked failed at startup and cleaned up).
- **Reconsider if:** multi-instance deployment is required.

## ADR-0004 – Month matching on `localDateTime`

- **Status:** Proposed
- **Context:** Immich `takenAt` filter compares `fileCreatedAt` (UTC). "December" is a
  local-time concept.
- **Decision:** Query UTC windows widened by ±14 h per year, then filter by the month
  of `localDateTime` in the application. Assets without `localDateTime` are skipped and
  counted.
- **Trade-offs:** Slight over-fetch at month edges.
- **Reconsider if:** Immich adds a server-side filter on local date parts.

## ADR-0005 – Minimum supported Immich version 3.2.0

- **Status:** Proposed — **owner decision needed**
- **Context:** The `filter` search API (with `personIds.any`, `or`, nullable
  `trashedAt`, cursor pagination) exists from v3.2.0. Older versions only have legacy
  fields where `personIds` means AND.
- **Alternatives:** Also support ≤ 3.1 via legacy fields and one search per person.
- **Decision:** Support ≥ 3.2.0 only.
- **Rationale:** One code path, fewer requests, the legacy fields are deprecated.
- **Trade-offs:** Users on older Immich must upgrade.
- **Reconsider if:** many users report being stuck on older versions.

## ADR-0006 – Single local admin account

- **Status:** Proposed — **owner decision needed**
- **Alternatives:** No auth (rely on proxy); OIDC; multi-user.
- **Decision:** One local admin, Argon2id hash in SQLite, first-run setup gated by a
  one-time token printed to the log. Optional trusted-proxy auth later, opt-in only.
- **Security:** Meets "authentication by default" without external dependencies.
- **Reconsider if:** multi-user profiles (future functionality) are scheduled.

## ADR-0007 – Database migrations

- **Status:** Open (issue #7)
- **Options:** Alembic + SQLAlchemy Core; a tiny ordered-SQL-file runner using
  `sqlite3` and `PRAGMA user_version`.
- **Leaning:** the tiny runner — standard library only, the schema is small. To be
  decided in issue #7.

## ADR-0008 – Tooling: uv, Ruff, Mypy (strict), Bandit, pip-audit

- **Status:** Proposed
- **Decision:** `uv` with a committed `uv.lock`; Ruff for lint + format (including
  `S` security rules); Mypy in strict mode; Bandit and pip-audit in CI.
- **Rationale:** Fast, reproducible, all open source, no SaaS accounts needed.
