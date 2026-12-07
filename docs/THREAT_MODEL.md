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

| Threat | Control |
|---|---|
| Unauthenticated access to photos/exports | Auth required on every route except `/healthz`, login and static assets; deny-by-default middleware; tests enumerate routes |
| Brute force | Argon2id hashing, per-IP and normalized username ceiling with reset on successful verification, plus a global per-process ceiling that counts successful attempts; bounded password workers; verify a dummy hash for unknown users |
| Session fixation / theft | New session ID on login and account change, SHA-256 session IDs at rest, strict cookies, idle and absolute timeouts; account changes revoke other sessions |
| CSRF | Per-session synchronizer token on mutations, signed double-submit token at login, same-origin Origin/Referer validation and Fetch Metadata when present. `Referrer-Policy: same-origin` preserves the origin on local browser form submissions and suppresses cross-site referrers |
| Spoofed proxy auth headers | No header-based auth; `--no-proxy-headers` by default, trusted proxy list must be configured explicitly |
| Default credentials (`admin`/`admin`, ADR-0006) | Password-change-only session until the default password is changed (no other route reachable); first login must happen locally — localhost-only binding by default, and remote access must not be enabled before the password is changed; startup log warning and persistent loopback-only login banner and authenticated admin banner while unchanged; login rate limiting |
| Privilege escalation between users | The central guard and the admin router dependency both check the live role. Mutations check the acting session and role inside the SQLite write transaction. A single write transaction guards last-admin deletion and demotion. Queries for settings, exclusions, profiles and export jobs must be owner-scoped when those routes are added. |
| Administrator recovery | Requires trusted host or container access. The local CLI can reset an existing admin only. A random temporary password goes to stdout once, session revocation commits with the reset, and the next login requires a password change. |

### 4.2 API credentials

| Threat | Control |
|---|---|
| Key leakage via logs/errors | `SecretStr`; configuration loaded once at startup through `load_settings()`, which emits a sanitized `ConfigError` (no input values, original `ValidationError` not chained); tests for direct and environment-sourced keys; CI checks container logs for a synthetic key; Immich client suppresses HTTPX/HTTP Core wire logs during requests and returns typed, sanitized errors without upstream bodies or exception chains |
| Key exposure to browser | Browser never talks to Immich; all thumbnails proxied |
| Over-privileged key | Documented minimum permissions; connection check rejects missing permissions, warns on extra or `all` permissions, and checks `isAdmin` with `GET /api/users/me` |
| Key at rest | Docker secret file (`*_FILE`) owned by UID 10001 with mode `0400`, read with a hard size bound, regular files only; never stored in SQLite or settings |

### 4.3 Application → Immich (boundary 2): SSRF and integrity

| Threat | Control |
|---|---|
| SSRF via user-supplied URLs | Immich URL is admin config (env), not a UI field; no endpoint accepts URLs; asset IDs validated as UUIDs before path construction |
| Person-thumbnail proxy abuse | Authenticated same-origin route accepts a UUID only and checks the saved Immich account. The client uses its configured origin and fixed allowlisted path. The proxy allows declared JPEG, PNG and WebP only, applies the byte limit and sends `nosniff` with private caching that varies by session cookie. |
| Review asset proxy abuse | UUID and size are validated. The server first checks membership in the authenticated user's active, unexpired SQLite review run and makes no Immich call on a miss. Authorized requests verify Immich identity and apply the raster MIME allowlist, media byte limit, `nosniff` and private, cookie-varying caching. |
| Redirect to other host carrying `x-api-key` | `follow_redirects=False`; any 3xx is an error |
| DNS rebinding | Base URL fixed at client construction; client sends requests only to that origin without ambient proxies; **residual** risk documented (see §5) |
| Modifying Immich data | Operation allowlist (method + path template) enforced in the client; read-only key permissions; security test that every non-allowlisted call raises before I/O |
| Oversized or compressed upstream response | Incremental byte limit on media, separate JSON cap, identity encoding only, per-attempt deadline and bounded concurrency |
| Changed Immich account | A successful check records the account UUID. A different UUID blocks validation and leaves the row unchanged. Discovery and people access verify `/users/me` against the saved UUID. A successful match is reused for 60 seconds per client and database, so an upstream account change may take up to 60 seconds to detect. A failed refresh blocks the operation (ADR-0014). |
| TLS downgrade | TLS verification always on; private CA via `IMMICH_MEMORIES_IMMICH_CA_BUNDLE`; no "insecure" switch. Plain `http://` is allowed for LAN servers but shown as a warning in the connection test |

### 4.4 Web application

| Threat | Control |
|---|---|
| XSS (people names, filenames from Immich are attacker-controllable) | Jinja2 autoescaping, strict CSP without `unsafe-inline`, no inline scripts, HTMX loaded from `/static` |
| Clickjacking | `frame-ancestors 'none'`, `X-Frame-Options: DENY` |
| IDOR on reviews | The application derives ownership from the authenticated session. Run IDs and page item IDs from forms are checked against that user's current run before mutations. A page save checks the current sorted and filtered slice. |
| IDOR on exports | Export IDs are random UUIDs **and** checked against the authenticated session/user |
| Path traversal | Server-generated filenames only; IDs validated; paths resolved and checked to be inside the job directory |
| SQL injection | Parameterised queries only |
| Information disclosure | Generic error pages; details only in server logs (redacted); `Cache-Control: no-store` on private responses |

### 4.5 Untrusted image content (boundary 3)

| Threat | Control |
|---|---|
| Decompression bomb | Max download bytes, `Image.MAX_IMAGE_PIXELS` set explicitly, header-only size check before full decode |
| Memory/CPU exhaustion | The MVP runs one export per process and handles one bounded image at a time in a worker thread. Subprocess isolation and per-job time limits are future hardening. |
| Exploits in native decoders (libjpeg, libheif, libwebp) | Patched dependencies (Dependabot, Trivy), only formats on an allowlist are opened, a separate decoder subprocess is future hardening |
| Metadata leakage in exports | All metadata stripped by default (re-encode without EXIF/XMP/ICC except sRGB); categories can be kept only via Settings (ADR-0011), GPS behind an explicit privacy warning; each export snapshots the choices it used |
| External converters | None; no `subprocess` calls to ImageMagick/ffmpeg |

### 4.6 Temporary storage and exports (boundary 4)

| Threat | Control |
|---|---|
| Disk exhaustion | Per-export size cap, max concurrent jobs, max retained exports, free-space check before start |
| Stale private data | Retention expiry, cleanup on cancel/failure, startup sweep of `tmp/` |
| Interference between jobs | Unique private paths per job UUID; atomic rename of finished ZIP |
| Other local users reading files | Files created with `0600`, directories `0700`, container runs as dedicated UID |

The SQLite database, its journals and pre-upgrade backups have mode `0600`.
Backups are kept under a `0700` directory and may contain the same private state
as the database, including local password hashes once #6 ships. Protect the
host volume and off-volume backups. Review runs retain private capture dates and
visible person names for up to 24 hours in the live database, plus the
cleanup interval. Backups can retain earlier copies. File modes do not encrypt storage or
protect it from a privileged host account. API keys and other connection
secrets stay in environment variables or secret files. Construct export
snapshots from explicitly selected export preferences and profile fields.

### 4.7 Supply chain (boundary 5)

| Threat | Control |
|---|---|
| Malicious/compromised dependency | `uv.lock` with hashes, small dependency set, pip-audit, Dependabot, review of new deps |
| Compromised GitHub Action | Actions pinned to commit SHAs, least-privilege `permissions`, `persist-credentials: false` |
| Secret leakage in repo | Gitleaks in CI, `.gitignore` for `.env`/`secrets/` |
| Publishing from untrusted PRs | **Planned (#18):** publish workflow runs only on tags/main; no secrets on `pull_request` from forks. Today no workflow has publishing credentials |
| Base image vulnerabilities | Digest-pinned slim image, `apt-get upgrade` at build time, pip removed from runtime, Trivy gate on fixable HIGH/CRITICAL plus an advisory report of all HIGH/CRITICAL including unfixed (job summary + artifact) for tracking exceptions, Dependabot for Docker |
| Telemetry via dependencies | FastAPI pulls in `opentelemetry-api`, which is a no-op without SDK/exporter; `tests/security/test_no_telemetry.py` fails if an SDK, exporter or similar backend is installed |

### 4.8 Container

Non-root UID 10001, read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`,
tmpfs `/tmp`, single writable volume `/data`, CPU/memory/PID limits, published on
`127.0.0.1` only, no Docker socket, no privileged mode.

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
