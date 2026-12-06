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
| Unauthenticated access to photos/exports | Auth required on every route except `/healthz`, login and static assets; deny-by-default router dependency; tests enumerate routes |
| Brute force | Argon2id hashing, per-IP + global login rate limiting, constant-time compare |
| Session fixation / theft | New session ID on login, `HttpOnly`, `Secure` (when HTTPS), `SameSite=Strict`, idle + absolute timeout, server-side session store |
| CSRF | Synchronizer token on all state-changing requests (HTMX sends header), `SameSite=Strict`, Origin check |
| Spoofed proxy auth headers | No header-based auth; `--no-proxy-headers` by default, trusted proxy list must be configured explicitly |
| Default credentials (`admin`/`admin`, ADR-0006) | Localhost-only binding by default; persistent UI banner and startup log warning while the default password is unchanged; login rate limiting; (recommended, pending owner) forced change at first login |
| Privilege escalation between users | Role check on user management and settings routes; users can only access their own export jobs; last admin cannot be removed |

### 4.2 API credentials

| Threat | Control |
|---|---|
| Key leakage via logs/errors | `SecretStr`, Pydantic `hide_input_in_errors`, log redaction filter, tests asserting the key never appears in logs or responses |
| Key exposure to browser | Browser never talks to Immich; all thumbnails proxied |
| Over-privileged key | Documented minimum permissions; connection test reads `GET /api/api-keys/me` and warns on extra or `all` permissions |
| Key at rest | Docker secret file (`*_FILE`), never stored in SQLite or settings |

### 4.3 Application → Immich (boundary 2): SSRF and integrity

| Threat | Control |
|---|---|
| SSRF via user-supplied URLs | Immich URL is admin config (env), not a UI field; no endpoint accepts URLs; asset IDs validated as UUIDs before path construction |
| Redirect to other host carrying `x-api-key` | `follow_redirects=False`; any 3xx is an error |
| DNS rebinding | Base URL fixed at startup; client sends requests only to that origin; **residual** risk documented (see §5) |
| Modifying Immich data | Operation allowlist (method + path template) enforced in the client; read-only key permissions; security test that every non-allowlisted call raises before I/O |
| TLS downgrade | TLS verification always on; private CA via `IMMICH_MEMORIES_IMMICH_CA_BUNDLE`; no "insecure" switch. Plain `http://` is allowed for LAN servers but shown as a warning in the connection test |

### 4.4 Web application

| Threat | Control |
|---|---|
| XSS (people names, filenames from Immich are attacker-controllable) | Jinja2 autoescaping, strict CSP without `unsafe-inline`, no inline scripts, HTMX loaded from `/static` |
| Clickjacking | `frame-ancestors 'none'`, `X-Frame-Options: DENY` |
| IDOR on exports | Export IDs are random UUIDs **and** checked against the authenticated session/user |
| Path traversal | Server-generated filenames only; IDs validated; paths resolved and checked to be inside the job directory |
| SQL injection | Parameterised queries only |
| Information disclosure | Generic error pages; details only in server logs (redacted); `Cache-Control: no-store` on private responses |

### 4.5 Untrusted image content (boundary 3)

| Threat | Control |
|---|---|
| Decompression bomb | Max download bytes, `Image.MAX_IMAGE_PIXELS` set explicitly, header-only size check before full decode |
| Memory/CPU exhaustion | Processing in a worker subprocess with `RLIMIT_AS`/`RLIMIT_CPU`, bounded concurrency, per-job time limit |
| Exploits in native decoders (libjpeg, libheif, libwebp) | Patched dependencies (Dependabot, Trivy), only formats on an allowlist are opened, worker isolation limits blast radius |
| Metadata leakage in exports | Metadata stripped by default (re-encode without EXIF/XMP/ICC except sRGB) |
| External converters | None; no `subprocess` calls to ImageMagick/ffmpeg |

### 4.6 Temporary storage and exports (boundary 4)

| Threat | Control |
|---|---|
| Disk exhaustion | Per-export size cap, max concurrent jobs, max retained exports, free-space check before start |
| Stale private data | Retention expiry, cleanup on cancel/failure, startup sweep of `tmp/` |
| Interference between jobs | One directory per job UUID; atomic rename of finished ZIP |
| Other local users reading files | Files created with `0600`, directories `0700`, container runs as dedicated UID |

### 4.7 Supply chain (boundary 5)

| Threat | Control |
|---|---|
| Malicious/compromised dependency | `uv.lock` with hashes, small dependency set, pip-audit, Dependabot, review of new deps |
| Compromised GitHub Action | Actions pinned to commit SHAs, least-privilege `permissions`, `persist-credentials: false` |
| Secret leakage in repo | Gitleaks in CI, `.gitignore` for `.env`/`secrets/` |
| Publishing from untrusted PRs | Publish workflow only on tags/main; no secrets on `pull_request` from forks |
| Base image vulnerabilities | Digest-pinned slim image, `apt-get upgrade` at build time, Trivy scan (fails on fixable HIGH/CRITICAL), Dependabot for Docker |
| Telemetry via dependencies | FastAPI pulls in `opentelemetry-api`, which is a no-op without SDK/exporter; `tests/security/test_no_telemetry.py` fails if an SDK, exporter or similar backend is installed |

### 4.8 Container

Non-root UID 10001, read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`,
tmpfs `/tmp`, single writable volume `/data`, CPU/memory/PID limits, published on
`127.0.0.1` only, no Docker socket, no privileged mode.

## 5. Abuse scenarios

1. *A guest on the Wi-Fi opens the app.* → Login required. If the default
   `admin`/`admin` password is still unchanged **and** the app is exposed beyond
   localhost, the guest gets in — hence the warnings and recommended forced change.
2. *The UI is port-forwarded to the internet.* → Rate-limited login, secure cookies;
   documentation strongly recommends VPN or an authenticating reverse proxy.
3. *A crafted HEIC in a shared album crashes or exploits the decoder.* → Limits +
   isolated worker; failure is reported per photo, export continues only if the user
   accepts a partial export.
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
