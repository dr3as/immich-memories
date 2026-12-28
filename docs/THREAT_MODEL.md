# Threat model

Status: initial version (v0.1.0). Review at every milestone and whenever a new input,
endpoint, outbound request, file write or dependency is added.

Method: asset-centric STRIDE over the data flows in [ARCHITECTURE.md](ARCHITECTURE.md).

## 1. Assets requiring protection

| Asset | Why it matters |
|---|---|
| Private family photos (thumbnails, originals, exports) | Children's images; misuse is high impact and irreversible |
| Photo metadata (GPS, dates, people's names, faces) | Reveals home address, routines, identities |
| Immich API key | Grants read access to the whole library (and more if over-scoped) |
| Application admin credentials and sessions | Gate to everything above |
| Export ZIPs on disk | Bulk copy of selected private photos |
| SQLite database | People selections, exclusions (indirectly reveals library contents) |
| Integrity of the Immich library | Must never be modified |

## 2. Actors

- **Owner/admin** – trusted, configures the container.
- **Household member** – may use the UI if given the password.
- **LAN attacker** – another device on the home network (compromised IoT, guest).
- **Internet attacker** – if the user exposes the UI via reverse proxy/port forward.
- **Malicious content** – a crafted image that ended up in Immich (e.g. shared album,
  messenger download).
- **Supply-chain attacker** – compromised PyPI package, GitHub Action or base image.

## 3. Trust boundaries

1. Browser ↔ Immich Memories (HTTP; TLS expected at the reverse proxy).
2. Immich Memories ↔ Immich server (HTTP/HTTPS on a private network).
3. Application process ↔ image decoding (untrusted bytes cross into native libraries).
4. Application ↔ filesystem (`/data`, temp dirs).
5. Build/CI ↔ registry ↔ deployment host (supply chain).

## 4. Threats and controls

### 4.1 Authentication and sessions (boundary 1)

| Threat | Control | Test or CI check |
|---|---|---|
| Unauthenticated access to photos/exports | Auth required on every route except `/healthz`, login and static assets; deny-by-default route guard; tests enumerate routes | `test_route_inventory_and_deny_by_default` |
| Brute force | Argon2id hashing, per-IP and normalized username ceiling with reset on successful verification, plus a global per-process ceiling that counts successful attempts; bounded password workers; verify a dummy hash for unknown users | `test_rate_limits_and_recovery`; `test_login_failures_match_and_unknown_user_verifies` |
| Session fixation / theft | New session ID on login and account change, SHA-256 session IDs at rest, strict cookies, idle and absolute timeouts; account changes revoke other sessions | `test_session_rotation_revocation_and_account_rename`; `test_expired_sessions_are_deleted`; `test_cookie_flags_and_trusted_proxy` |
| CSRF | Per-session synchronizer token on mutations, signed double-submit token at login, same-origin Origin/Referer validation and Fetch Metadata when present. `Referrer-Policy: same-origin` preserves the origin on local browser form submissions and suppresses cross-site referrers | `test_csrf_validation_for_all_mutating_routes`; `test_review_and_export_posts_require_csrf`; `test_people_post_csrf_limit_and_identity` |
| Spoofed proxy auth headers | No header-based auth; `--no-proxy-headers` by default, trusted proxy list must be configured explicitly | test_cookie_flags_and_trusted_proxy (trusted proxy behavior); Open gaps |
| Default credentials (`admin`/`admin`, ADR-0006) | Password-change-only session until the default password is changed (no other route reachable); first login must happen locally — localhost-only binding by default, and remote access must not be enabled before the password is changed; startup log warning and persistent loopback-only login banner and authenticated admin banner while unchanged; login rate limiting | `test_route_inventory_and_deny_by_default`; `test_login_banner_uses_effective_loopback_address`; `test_banner_shown_to_signed_in_admin_until_default_account_renamed`; Open gaps |
| Privilege escalation between users | The central guard and the admin router dependency both check the live role. Mutations check the acting session and role inside the SQLite write transaction. A single write transaction guards last-admin deletion and demotion. Queries for settings, exclusions, profiles and export jobs must be owner-scoped when those routes are added. | `test_admin_browser_flows`; `test_two_concurrent_admin_removals_leave_one`; `test_export_profiles_and_metadata_are_per_user` |
| Administrator recovery | Requires trusted host or container access. The local CLI can reset an existing admin only. A random temporary password goes to stdout once, session revocation commits with the reset, and the next login requires a password change. | `test_recovery_cli_and_startup_banner` |

### 4.2 API credentials

| Threat | Control | Test or CI check |
|---|---|---|
| Key leakage via logs/errors | `SecretStr`; configuration loaded once at startup through `load_settings()`, which emits a sanitized `ConfigError` (no input values, original `ValidationError` not chained); tests for direct and environment-sourced keys; CI checks container logs for a synthetic key; Immich client suppresses HTTPX/HTTP Core wire logs during requests and returns typed, sanitized errors without upstream bodies or exception chains | `tests/unit/test_config.py`; `test_api_key_absent_from_errors_logs_and_reprs`; `test_search_html_errors_and_result_cap_message`; Compose smoke test |
| Key exposure to browser | Browser never talks to Immich; all thumbnails proxied | `test_thumbnail_proxy_validates_auth_uuid_type_and_size`; `test_review_shuffle_thumbnail_hardening_and_retention` |
| Over-privileged key | Documented minimum permissions; connection check rejects missing permissions, warns on extra or `all` permissions, and checks `isAdmin` with `GET /api/users/me` | `test_missing_permissions_are_listed_and_stop_identity`; `test_all_and_extra_permissions_admin_and_http_warnings` |
| Key at rest | Docker secret file (`*_FILE`) owned by UID 10001 with mode `0400`, read with a hard size bound, regular files only; never stored in SQLite or settings | `tests/unit/test_config.py`; `test_no_secret_columns_besides_password_hash`; Open gaps |

### 4.3 Application → Immich (boundary 2): SSRF and integrity

| Threat | Control | Test or CI check |
|---|---|---|
| SSRF via user-supplied URLs | Immich URL is admin config (env), not a UI field; no endpoint accepts URLs; asset IDs validated as UUIDs before path construction | `test_invalid_immich_urls`; `test_invalid_asset_and_person_ids_and_thumbnail_size_stop_before_io` |
| Person-thumbnail proxy abuse | Authenticated same-origin route accepts a UUID only and checks the saved Immich account. The client uses its configured origin and fixed allowlisted path. The proxy allows declared JPEG, PNG and WebP only, applies the byte limit and sends `nosniff` with private caching that varies by session cookie. | `test_thumbnail_proxy_validates_auth_uuid_type_and_size` |
| Review asset proxy abuse | UUID and size are validated. The server first checks membership in the requested review run, export failure list or exclusion list owned by the authenticated user and makes no Immich call on a miss. Authorized requests verify Immich identity and apply the raster MIME allowlist, media byte limit, `nosniff` and private, cookie-varying caching. | `test_review_shuffle_thumbnail_hardening_and_retention` |
| Redirect to other host carrying `x-api-key` | `follow_redirects=False`; any 3xx is an error | `test_non_retryable_status` |
| DNS rebinding | Base URL fixed at client construction; client sends requests only to that origin without ambient proxies; **residual** risk documented (see §5) | test_non_retryable_status (redirects); Open gaps |
| Modifying Immich data | Operation allowlist (method + path template) enforced in the client; read-only key permissions; security test that every non-allowlisted call raises before I/O | `tests/security/test_immich_allowlist.py` |
| Oversized or compressed upstream response | Incremental byte limit on media, separate JSON cap, identity encoding only, per-attempt deadline and bounded concurrency | `test_oversized_download_aborts_stream`; `test_media_uses_longer_attempt_deadline`; `test_concurrent_requests_are_bounded`; Open gaps |
| Changed Immich account | A successful check records the account UUID. A different UUID blocks validation and leaves the row unchanged. Discovery and people access verify `/users/me` against the saved UUID. A successful match is reused for 60 seconds per client and database, so an upstream account change may take up to 60 seconds to detect. A failed refresh blocks the operation (ADR-0014). | `test_identity_insert_update_and_refusal`; `test_failed_thumbnail_identity_refresh_is_shared_then_retried` |
| TLS downgrade | TLS verification always on; private CA via `IMMICH_MEMORIES_IMMICH_CA_BUNDLE`; no "insecure" switch. Plain `http://` is allowed for LAN servers but shown as a warning in the connection test | `test_ca_bundle_keeps_tls_verification`; `test_all_and_extra_permissions_admin_and_http_warnings` |

### 4.4 Web application

| Threat | Control | Test or CI check |
|---|---|---|
| XSS (people names, filenames from Immich are attacker-controllable) | Jinja2 autoescaping, strict CSP without `unsafe-inline`, no inline scripts, HTMX loaded from `/static` | `test_review_paging_selection_sort_preview_and_user_isolation`; `test_security_headers_present`; Open gaps |
| Clickjacking | `frame-ancestors 'none'`, `X-Frame-Options: DENY` | `test_security_headers_present` |
| IDOR on reviews | The application derives ownership from the authenticated session. Run IDs and page item IDs from forms are checked against the explicit run owned by that user before mutations. A page save checks the current sorted and filtered slice. | `test_review_paging_selection_sort_preview_and_user_isolation`; `test_review_navigation_saves_page_and_validates_the_current_view` |
| IDOR on exports | Export IDs are random UUIDs **and** checked against the authenticated session/user | `test_export_zip_progress_and_owner_scope`; see #20 for the cancellation route |
| Path traversal | Server-generated filenames only; IDs validated; download opens a UUID-derived basename in the private export directory and refuses symlinks | test_export_zip_progress_and_owner_scope (download UUID validation); Open gaps |
| SQL injection | Parameterised queries only | `test_database_has_no_dynamically_built_sql` |
| Information disclosure | Generic error pages; details only in server logs (redacted); `Cache-Control: no-store` on private responses | `test_search_html_errors_and_result_cap_message`; `test_login_failures_match_and_unknown_user_verifies`; `test_admin_browser_flows`; `test_security_headers_present` |

### 4.5 Untrusted image content (boundary 3)

| Threat | Control | Test or CI check |
|---|---|---|
| Decompression bomb | Max download bytes, `Image.MAX_IMAGE_PIXELS` set explicitly, header-only size check before full decode | `test_reject_bomb_and_unsupported_format`; `test_oversized_download_aborts_stream` |
| Memory/CPU exhaustion | The MVP runs one export per process and handles one bounded image at a time in a worker thread. Subprocess isolation and per-job time limits are future hardening. | `test_large_jpeg_draft_bounds_peak_rss`; Open gaps |
| Exploits in native decoders (libjpeg, libheif, libwebp) | Patched dependencies (Dependabot, Trivy), only formats on an allowlist are opened, a separate decoder subprocess is future hardening | `test_reject_bomb_and_unsupported_format`; Trivy gate; Open gaps |
| Metadata leakage in exports | All metadata stripped by default (re-encode without EXIF/XMP/ICC except sRGB); categories can be kept only via Settings (ADR-0011), GPS behind an explicit privacy warning; each export snapshots the choices it used | `test_orientation_and_metadata_categories`; `test_export_profiles_and_metadata_are_per_user`; Open gaps |
| External converters | None; no `subprocess` calls to ImageMagick/ffmpeg | Open gaps |

### 4.6 Temporary storage and exports (boundary 4)

| Threat | Control | Test or CI check |
|---|---|---|
| Disk exhaustion | Per-export size cap, max concurrent jobs, max retained exports, free-space check before start | test_export_zip_progress_and_owner_scope (ZIP byte cap); Open gaps |
| Stale private data | 24-hour retention of export ZIPs and failed-photo IDs (history rows stay until the owner deletes them), cleanup on failure, startup sweep of interrupted exports and orphaned `.part` files | `test_export_restart_cleans_partial_and_marks_interrupted_job`; `test_export_zip_progress_and_owner_scope`; `test_lifespan_sweeps_expired_export_but_keeps_history`; see #20 for cancellation |
| Interference between jobs | Unique private paths per job UUID; atomic rename of finished ZIP | test_export_zip_progress_and_owner_scope (completed ZIP); Open gaps |
| Other local users reading files | Files created with `0600`, directories `0700`, container runs as dedicated UID | test_private_files_and_pragmas_on_multiple_connections (database files); Open gaps |

The SQLite database, its journals and pre-upgrade backups have mode `0600`.
Backups are kept under a `0700` directory and may contain the same private state
as the database, including local password hashes once #6 ships. Protect the
host volume and off-volume backups. Saved searches retain private capture
dates and visible person names until deleted, evicted under the per-user cap
or removed with the user's account. Backups can retain earlier copies. File modes do not encrypt storage or
protect it from a privileged host account. API keys and other connection
secrets stay in environment variables or secret files. Construct export
snapshots from explicitly selected export preferences and profile fields.
`test_private_files_and_pragmas_on_multiple_connections` covers SQLite file
permissions. `test_no_secret_columns_besides_password_hash` checks the schema.
See Open gaps for retention in backups and export snapshot field coverage.

### 4.7 Supply chain (boundary 5)

| Threat | Control | Test or CI check |
|---|---|---|
| Malicious/compromised dependency | `uv.lock` with hashes, small dependency set, pip-audit, Dependabot, review of new deps | CI pip-audit; Open gaps |
| Compromised GitHub Action | Actions pinned to commit SHAs, least-privilege `permissions`, `persist-credentials: false` | Open gaps |
| Secret leakage in repo | Gitleaks in CI, `.gitignore` for `.env`/`secrets/` | CI Gitleaks; Open gaps |
| Publishing from untrusted PRs | **Planned (#18):** publish workflow runs only on tags/main; no secrets on `pull_request` from forks. Today no workflow has publishing credentials | Open gaps |
| Base image vulnerabilities | Digest-pinned slim image, `apt-get upgrade` at build time, pip removed from runtime, Trivy gate on fixable HIGH/CRITICAL plus an advisory report of all HIGH/CRITICAL including unfixed (job summary + artifact) for tracking exceptions, Dependabot for Docker | CI Trivy gate and advisory report; Open gaps |
| Telemetry via dependencies | FastAPI pulls in `opentelemetry-api`, which is a no-op without SDK/exporter; `tests/security/test_no_telemetry.py` fails if an SDK, exporter or similar backend is installed | `test_telemetry_backends_not_installed` |

### 4.8 Container

Non-root UID 10001, read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`,
tmpfs `/tmp`, single writable volume `/data`, CPU/memory/PID limits, published on
`127.0.0.1` only, no Docker socket, no privileged mode. See Open gaps.

## 5. Abuse scenarios

1. *A guest on the Wi-Fi opens the app.* → Login required. If the default
   `admin`/`admin` password is still unchanged **and** the app is already exposed
   beyond localhost, the guest can log in first and take over the account by setting
   the password. Mitigated operationally: first login locally, remote access only
   afterwards (documented in docs/CONFIGURATION.md).
2. *The UI is port-forwarded to the internet.* → Rate-limited login, secure cookies;
   documentation strongly recommends VPN or an authenticating reverse proxy.
3. *A crafted HEIC in a shared album crashes or exploits the decoder.* → Download and pixel limits apply. Supported decoder failures are counted per photo, and the job page identifies partial exports. Native decoder isolation is future hardening.
4. *An attacker who can edit person names in Immich injects script.* → Autoescape + CSP.
5. *A download link for a ZIP is shared.* → Requires session; links are not bearer
   tokens.
6. *Immich DNS name is re-pointed to a malicious host.* → TLS verification fails for
   HTTPS. For plain HTTP this is a residual risk.

## 6. Residual risks

- Plain-HTTP Immich on a LAN exposes the API key and photos to anyone who can sniff
  that network segment. Documented; HTTPS recommended.
- DNS rebinding/spoofing against plain-HTTP Immich cannot be fully prevented without
  pinning an IP address (possible future option).
- Native decoder vulnerabilities between disclosure and patch.
- Every user can see all photos the Immich key can see; there is no per-person
  authorization between users of this app.
- Default credentials until changed (ADR-0006).
- An Immich API key with more permissions than needed: the app warns but cannot
  enforce Immich-side scoping.

## Open gaps

- Deployment policy checks for loopback-only initial setup, rejecting untrusted
  proxy headers at the server boundary, and secret-file owner and mode.
- Direct assertions for ambient proxy suppression, JSON response caps,
  compressed response refusal, and self-hosted-only script loading.
- Export symlink refusal, overlapping jobs and atomic publication under
  contention, export file permissions, and end-to-end EXIF snapshot coverage.
  The ZIP cap is tested. Free-space preflight and a retained-export count cap
  remain unimplemented. Cancellation route coverage is tracked with #20.
- Decoder isolation and per-job time limits remain future hardening. There is
  no dedicated check for external converter invocations or native decoder
  patch freshness beyond dependency and image scans.
- Direct checks for which review rows survive in backups and which fields are
  stored in export snapshots.
- Supply-chain and deployment policy assertions for lock and action pinning,
  workflow permissions and publishing credentials, ignore rules, image build
  policy, and container runtime restrictions. Existing CI runs dependency,
  secret and image scanners.
