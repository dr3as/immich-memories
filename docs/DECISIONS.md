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
  and year of `localDateTime` in the application. Immich 3.2.0–3.4.x requires a
  non-null `localDateTime`. The client rejects missing or null dates as a schema
  error. Discovery skips and counts capture wall times before 1900 or after
  current UTC time plus 14 hours.
- **Trade-offs:** Slight over-fetch at month edges.
- **Reconsider if:** Immich adds a server-side filter on local date parts.

## ADR-0005 – Minimum supported Immich version 3.2.0

- **Status:** Accepted (owner, 2026-12-06)
- **Context:** The `filter` search API (with `personIds.any`, `or`, nullable
  `trashedAt`, cursor pagination) exists from v3.2.0. Older versions only have legacy
  fields where `personIds` means AND.
- **Alternatives:** Also support ≤ 3.1 via legacy fields and one search per person.
- **Decision:** Support ≥ 3.2.0 only.
- **Rationale:** One code path, fewer requests, the legacy fields are deprecated.
- **Trade-offs:** Users on older Immich must upgrade.
- **Reconsider if:** many users report being stuck on older versions.

## ADR-0006 – Local user accounts with default admin login

- **Status:** Accepted (owner, 2026-12-06)
- **Alternatives considered:** single admin with one-time setup token; no auth (rely
  on proxy); OIDC.
- **Decision:**
  - Authentication is required. Accounts are stored locally (Argon2id hashes in
    SQLite).
  - On first start a default account **`admin` / `admin`** exists. Its username and
    password can be changed.
  - Additional user accounts can be created (and removed) from the UI.
  - **Accepted (owner, 2026-12-06):** exclusions, export profiles, settings and
    export jobs are per user. Immich identity and the perceptual-hash cache are shared.
- **Assumptions (change if wrong):**
  - Two roles: *admin* (manages users and application settings) and *user* (search,
    review, export). The default account is an admin; the last admin cannot be
    deleted or demoted.
- **Security implications:** A well-known default password is a takeover risk if the
  UI is reachable before it is changed. Mitigations: localhost-only binding in the
  example deployment; a persistent warning banner while the default password is in
  use; login rate limiting; the container log warns on every start while the default
  password is unchanged.
- **Banner visibility (owner):** The login banner is limited to effective
  loopback client addresses (`127.0.0.1` and `::1`) after trusted-proxy
  handling. Signed-in administrators see the banner from any client IP. The
  startup log warning also remains.
- **Forced password change (owner, 2026-12-06):** while the default password is in
  use, a login yields a *password-change-only* session: every route except
  "change password" and "log out" is refused until the password is changed. This
  must be in place before any photo route ships.
- **Operational rule:** the first login and password change must happen locally
  (the example deployment binds to `127.0.0.1`). Remote access through a reverse
  proxy or VPN must not be enabled until the default password has been changed.
  Warnings and rate limits alone do not prevent a first successful login with a
  known password.
- **Reconsider if:** the app is commonly exposed beyond localhost, or OIDC is
  requested.

## ADR-0007 – Database migrations

- **Status:** Accepted (owner, 2026-12-06)
- **Decision:** Use Alembic and SQLAlchemy 2.x with a synchronous SQLite engine
  backed by Python's standard-library `sqlite3` driver. Run forward-only
  migrations programmatically at startup with SQLite batch mode.
- **Rationale:** Alembic provides versioned upgrades and automatic schema
  comparison. SQLAlchemy supplies bind parameters, typed columns, and shared
  metadata for migration generation.
- **Trade-offs:** Two direct runtime dependencies and explicit migration
  maintenance. SQLite still serializes writers, and a non-empty upgrade needs
  enough disk space for a backup.
- **Reconsider if:** Concurrent writes or multi-instance deployment exceed
  SQLite's locking model, or migration tooling stops meeting the project's needs.

## ADR-0009 – Include partner-shared photos

- **Status:** Accepted (owner, 2026-12-06)
- **Context:** Immich search returns the key owner's assets and assets shared with
  them by partners.
- **Decision:** Partner photos are included in discovery. No extra filter is applied.
- **Rationale:** Family photos are often taken on a partner's phone.
- **Constraints (verified in source, v3.2.0–v3.4.2):** only partners that the key
  owner has enabled in their timeline are searched; a partner photo only matches if
  a visible face is linked to a selected person group.
- **Trade-offs:** Exclusions and duplicates must handle assets owned by another
  Immich user (keyed by asset ID, which is globally unique).

## ADR-0010 – Edited or original version is user-selectable

- **Status:** Accepted (owner, 2026-12-06)
- **Decision:** The user chooses whether exports use the edited version (Immich
  `edited=true`) or the original. Default: edited when an edit exists, since that is
  what Immich shows.
- **Placement:** an option on the export profile, overridable per export
  (implementation detail, to be confirmed in #14/#15).

## ADR-0011 – Metadata preservation chosen in Settings

- **Status:** Accepted (owner, 2026-12-06)
- **Decision:** A Settings page lets the user choose which metadata to keep in
  exported JPEGs. Default: strip all metadata. Choices are per category, at least:
  capture date/time, camera information, GPS location. GPS is shown with a clear
  privacy warning.
- **Security implications:** Default protects location privacy; keeping GPS is an
  explicit, informed choice.
- **Snapshot:** an export job stores a copy of the metadata choices (and profile)
  that were active when it started; changing Settings later does not affect it.
- **Note:** Replaces the per-profile "metadata preservation preference" in
  PROJECT_PLAN §5 with a per-user setting. Independent of the
  edited/original choice (ADR-0010).

## ADR-0008 – Tooling: uv, Ruff, Mypy (strict), Bandit, pip-audit

- **Status:** Proposed
- **Decision:** `uv` with a committed `uv.lock`; Ruff for lint + format (including
  `S` security rules); Mypy in strict mode; Bandit and pip-audit in CI.
- **Rationale:** Fast, reproducible, all open source, no SaaS accounts needed.

## ADR-0012 – Bound Immich downloads before returning media

- **Status:** Proposed
- **Context:** Thumbnails and originals can be large or fail after some bytes
  arrive. The initial consumers need complete media for image processing.
- **Alternatives:** Yield chunks directly to consumers, or stream to temporary
  files and hand off the path.
- **Decision:** Read response chunks under a configurable per-response limit and
  return bytes only after a complete successful attempt. Ask for identity encoding
  and reject compressed bodies. Limit the number of concurrent requests per client.
- **Rationale:** Consumers see a complete result or a typed failure. Retries cannot
  duplicate previously returned bytes. The client creates no temporary photo files.
- **Trade-offs:** A successful response is held in memory. Callers must also bound
  how many finished buffers they retain.
- **Reconsider if:** Export workloads need larger downloads or direct streaming to
  a scoped temporary file.

## ADR-0013 – Use Core tables for local persistence

- **Status:** Proposed
- **Decision:** Declare tables in SQLAlchemy Core metadata and use normal SQL
  transactions. Store one typed settings row per user with database defaults.
  Issue #6 creates that row in the same transaction as the user. Readers must
  use the stored row and report a missing row instead of substituting defaults.
  Record export choices in an export job's JSON snapshot.
- **Rationale:** Core keeps SQL and transaction boundaries explicit and avoids
  ORM identity state. Typed settings let SQLite enforce defaults and constraints.
  Job snapshots preserve the settings the job used after preferences change.
- **Trade-offs:** Adding a setting requires a migration. The app must update
  `username_key` alongside the display username and normalize lookup inputs
  with the same NFKC and case-folding function. SQLite enforces plain uniqueness
  on stored keys, so standard SQLite tools can work without application hooks.
- **Reconsider if:** The app needs independently extensible settings or object
  relationships become hard to maintain with Core.

## ADR-0014 – Identify the Immich connection by account UUID

- **Status:** Proposed
- **Decision:** Record the verified Immich account UUID and last seen version in
  the existing instance singleton. Allowlisted operations expose the user's UUID
  and no stable server ID. The base URL is deployment configuration and can
  change when a server or reverse proxy moves.
- **Rationale:** Account changes can change the visibility of assets referenced
  by exclusions and hashes. An atomic conditional upsert records the first account
  and refreshes the version only when the account still matches.
- **Security implications:** A different UUID returns a blocking report and
  preserves the prior row. Before searching, discovery (#9) must fetch
  `GET /users/me` and compare its UUID with the saved instance row. Discovery
  and people access reuse a successful comparison for up to 60 seconds per
  client and database. Once it expires, a missing row, a different UUID or an
  unsuccessful refresh blocks access. The startup report in
  `app.state.connection_report` is diagnostic only. Reset and reconciliation are a separate admin workflow.
- **Trade-offs:** A cloned server can retain the same account UUID. This check
  establishes account continuity and cannot independently prove server identity.
- **Reconsider if:** A stable server identifier becomes available through an
  approved operation.

## ADR-0015 – Protect login with a signed double-submit token

- **Status:** Proposed
- **Decision:** Issue a ten-minute random token signed with a process-local HMAC
  key. Deliver it to the login form and an HttpOnly SameSite=Strict cookie. Check
  the signature, expiry, cookie and submitted token, and the request origin.
  Authenticated requests use a synchronizer token stored on the session.
- **Rationale:** Validating login CSRF before password verification avoids
  storing anonymous sessions. A client cannot mint its own signed cookie.
- **Trade-offs:** Restarting the process invalidates outstanding login forms.
  The default deployment runs one worker. Multi-worker use would need a common
  signing key or request affinity.
- **Reconsider if:** The application supports multiple workers or replaces
  local login with an external identity provider.

## ADR-0016 – Admin changes and recovery share the SQLite write boundary

**Status** Proposed

Admin writes use SQLite `BEGIN IMMEDIATE`. Under the same write reservation,
the app checks the acting session and role and prevents deletion or demotion of
the last admin. Account creation includes the settings row. A password reset
updates the hash and revokes all sessions in the same transaction.

Recovery uses an offline-capable command against the configured database.
Container or host access authorizes it to reset an existing admin. The random
temporary password is printed once to stdout after commit. The reset forces a
password change and never creates or promotes an account.

At startup Argon2 identifies admins using the default password. The app keeps
their account ID, displayed username and verified hash in memory, and compares
them with the live database before showing the banner. Login rehashes preserve
the match. The banner clears on password change, rename, deletion or demotion
once no other match remains. A database read while a startup match exists is
the trade-off for prompt visibility of changes by the recovery process. Direct
database edits that introduce default credentials require a restart to detect.

## ADR-0017 – Bound historical discovery queries

- **Status:** Proposed
- **Decision:** Default to all eligible years from 1900, excluding the
  configured timezone's current year. Cap the range at 200 year branches.
  If a range without an explicit lower bound reaches the cap, keep the most
  recent eligible years. Reject explicit ranges that exceed the cap. Accept
  up to 25 selected people per query.
- **Rationale:** 1900 covers historical collections while matching the minimum
  plausible capture year. Explicit limits bound request size and backend work.
- **Trade-offs:** Discovery returns newest-first. The default limits are 2,000
  kept items, 25,000 inspected rows and 100 pages. Issue #10 makes the result cap
  configurable and derives scan and page budgets from it. A scan can stop
  before filling the kept result slots.
- **Reconsider if:** Immich supports querying local date parts directly or
  live testing shows a smaller practical limit for filter branches.


## ADR-0018 – Keep saved people until the next explicit save

- **Status:** Proposed
- A directory read counts saved people that are now missing or hidden. The
  user sees a notice and the preference remains untouched until their next
  save. A save atomically replaces choices for that application user only.
- Unnamed people are available through an explicit view. Switching views
  preserves saved unnamed choices even when the form does not show them.
  When the bounded directory is incomplete, unscanned saved IDs also stay
  in the preference. Absence from a partial list cannot establish staleness.
- The directory scan limit is 2,000 entries. The per-user selection limit is
  25, matching discovery. A user at the limit may need to open the unnamed
  view to remove a saved unnamed choice before adding another.

## ADR-0019 – Persist one expiring review run per user

- **Status:** Superseded by ADR-0021
- **Context:** Paging, sorting and selection must preserve one search snapshot
  without repeating Immich discovery or exposing unrestricted asset previews.
- **Decision:** Keep one review run per user in SQLite. A successful new
  search atomically replaces that user's run. Save only the query settings,
  the stop reason and minimal preview metadata for assets within the
  discovery cap. Start with all assets selected. Use the run's random seed
  for a stable ordering across pages and change it on shuffle.
- **Security:** Authorize previews and mutations against the current user's
  active run. Check the current page slice before saving checkbox changes.
  Do not store photo bytes, hidden names or Immich credentials in review
  rows. An active run expires after 24 hours. Startup and session cleanup
  remove expired rows. Earlier metadata can remain in SQLite backups.
- **Trade-offs:** Tabs for the same user share one run. A new search replaces
  the previous run, and expired runs must be searched again. The UI follows
  the browser's system theme preference.
- **Reconsider if:** Users need named reviews, multiple concurrent runs, or
  a different retention period.

## ADR-0020 – Scope permanent exclusions to the configured Immich account

- **Status:** Proposed
- **Decision:** Store exclusions per application user and asset UUID. The
  saved Immich identity and its verification under ADR-0014 bind those IDs
  to the single configured Immich account. No instance column is needed.
- **Trade-offs:** Restoring permits future searches to return the photo.
  A successful exclusion removes it from the current review immediately.

## ADR-0021 – Keep owner-scoped saved searches

- **Status:** Proposed
- **Decision:** Store up to 50 review runs per user. Search names are generated
  from the query unless the owner supplies a custom name. A new search may
  replace the oldest run without a custom name. If all 50 have custom names,
  the user must delete one before creating another.
- **Ownership:** Resolve gallery, preview and mutations against the run ID and
  authenticated user. Exports snapshot their work at queue time and retain the
  source UUID even when the search is deleted.
- **Trade-offs:** Saved searches retain photo metadata longer. Owners can
  remove a saved search directly, and deleting an account removes all its
  searches. Database backups can retain earlier copies.

## ADR-0022 – Keep export history until the owner deletes it

- **Status:** Accepted (owner decision, 2026-12-28)
- **Decision:** Keep the export job row (status, counts, size, dates and export
  choices) until its owner deletes it or the account is removed. The ZIP and
  the IDs of failed photos are still removed 24 hours after the job is created.
- **Progress:** Keep reloading the job page while an export runs. HTMX polling
  is not added, so the app still ships no JavaScript.
- **Trade-offs:** Export metadata is stored longer and the list has no size
  limit. Database backups can retain deleted entries.
