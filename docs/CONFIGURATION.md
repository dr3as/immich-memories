# Configuration

All settings are environment variables with the prefix `IMMICH_MEMORIES_`. Secrets
can be supplied as files (Docker secrets) through the matching `*_FILE` variable.
User preferences (selected people, profiles, theme, …) are stored in the application
database, not here.

## Settings implemented so far

| Variable | Default | Description |
|---|---|---|
| `IMMICH_MEMORIES_IMMICH_URL` | – | Base URL of Immich, e.g. `https://immich.example.lan`. `http`/`https` only; no credentials, query string or fragment. Trailing slash is removed. |
| `IMMICH_MEMORIES_IMMICH_API_KEY` | – | Immich API key (ASCII). Prefer the `_FILE` variant. |
| `IMMICH_MEMORIES_IMMICH_API_KEY_FILE` | – | Path to a file containing the API key (e.g. `/run/secrets/immich_api_key`). Regular file, max 4 KiB, UTF-8, one token. Cannot be combined with the variable above. |
| `IMMICH_MEMORIES_IMMICH_CA_BUNDLE` | – | CA bundle for an Immich server using a private CA. TLS verification cannot be disabled. |
| `IMMICH_MEMORIES_IMMICH_MAX_DOWNLOAD_BYTES` | `67108864` (64 MiB) | Positive byte limit per thumbnail or original download. The client stops reading when the limit is exceeded. Set it in the environment or in Compose’s `.env` file. |
| `IMMICH_MEMORIES_MAX_IMAGE_PIXELS` | `60000000` (60 MP) | Maximum source and output pixel count per export image. The default limits memory use in the 1 GiB Compose container. |
| `IMMICH_MEMORIES_MAX_EXPORT_BYTES` | `2147483648` (2 GiB) | Maximum size of one ZIP archive, including ZIP headers. |
| `IMMICH_MEMORIES_SESSION_IDLE_SECONDS` | `7200` | Session idle timeout in seconds. Must be positive and at most the absolute timeout. |
| `IMMICH_MEMORIES_SESSION_ABSOLUTE_SECONDS` | `86400` | Absolute session lifetime in seconds. Maximum 30 days. |
| `IMMICH_MEMORIES_TRUSTED_PROXIES` | empty | Comma-separated IPs and CIDRs of reverse proxies permitted to send forwarded client IP and scheme headers. |
| `IMMICH_MEMORIES_TIMEZONE` | `UTC` | IANA timezone (e.g. `Europe/Oslo`) used to decide the current month and year. |
| `IMMICH_MEMORIES_DATA_DIR` | `/data` | Writable directory for the database and exports. |

Configuration is validated when the application starts. Invalid configuration (for
example a malformed URL, an unknown timezone or an unreadable secret file) stops the
container with an error that names the setting but never echoes its value. The
health check only reports liveness, never configuration.

## SQLite database

The app creates `immich-memories.db` inside `IMMICH_MEMORIES_DATA_DIR`. The
directory must already exist and be writable by the application. Docker uses
the `/data` volume owned by UID/GID 10001. Bind mounts must grant that UID
write and traverse access. For direct development, create and configure a
local `data/` directory as described in [DEVELOPMENT.md](DEVELOPMENT.md).

The database and SQLite WAL and shared-memory files use mode `0600`. Each
application connection enables foreign keys, WAL, a 5-second busy timeout and
`synchronous=NORMAL`. Keep the data volume on a local filesystem with SQLite
locking support.

Startup upgrades the schema before serving requests. Before upgrading a
non-empty database, SQLite takes a consistent copy in `backups/`, including
committed changes still in the WAL. Backups use mode `0600` in a directory with
mode `0700`. The app retains the three latest automatic copies. An unknown or
newer revision stops startup without migrating the database. To roll back the
app, stop it and restore a backup compatible with the older version. Keep a
copy of the current database and any SQLite sidecars outside the restore
location before replacing it. The automatic copies are stored on the same
volume and do not replace an off-volume backup.

## Secret file permissions

With Docker Compose (non-Swarm), a file secret is bind-mounted with the host file's
owner and mode. The container runs as UID/GID `10001`, so make the file readable by
that user only, not world-readable:

```bash
mkdir -p secrets
printf '%s' 'your-immich-api-key' > secrets/immich_api_key
sudo chown 10001:10001 secrets/immich_api_key
sudo chmod 0400 secrets/immich_api_key
```

## Immich API key

Create the key in Immich under *Account settings → API keys* with only these
permissions (see [IMMICH_API.md](IMMICH_API.md)):

`user.read`, `person.read`, `asset.read`, `asset.view`, `asset.download`

Do not use a key with the `all` permission or an admin account's key.

## Check the Immich connection

Startup runs the check once in the background. The application can start when
Immich is unconfigured or unavailable. Startup logs include each finding’s
code and severity. To run the same check on demand from the Docker host:

```sh
docker compose exec immich-memories python -m app.check_connection
```

The command prints actionable findings and exits with `0` for OK, `1` for warnings,
and `2` for errors. Replace an admin, `all`, or over-scoped key with a non-admin
key holding only the required permissions. Plain HTTP is allowed on a trusted
LAN and produces a warning. Prefer HTTPS and set `IMMICH_MEMORIES_IMMICH_CA_BUNDLE`
if your server uses a private CA.

If the check reports a changed account, restore the previous connection. The
check preserves the existing identity and its data. Reset and reconciliation
will be added in a later admin workflow.

## First login

The first start creates the account `admin` with password `admin` (ADR-0006). The
first login only allows changing the password; nothing else is accessible until it is
changed.

**Do the first login locally** (`http://127.0.0.1:8080` on the Docker host, or an SSH
tunnel). Do not enable remote access through a reverse proxy or VPN until the default
password has been changed: anyone who reaches the login page first could set the
password themselves.

Use 12–1024 characters for a replacement password. It must differ from the
current password, the default password and the username. There are no
composition rules. The app allows five attempts per client IP and normalized
username in a 60-second window. A successful login or current-password
verification clears that pair's counter. The global ceiling of 60 admitted
attempts per window still counts successes. These limits cover sign-in and
self-service account changes, are per process and reset on restart.

Behind Docker’s published port, the app sees the Docker bridge gateway as the
client IP even when the browser uses the host’s loopback address. The login
page hides the default-password banner because the connection appears non-local. Change the
initial admin password immediately after the first start.

## Manage application users

Administrators can open **Manage users** to list accounts, create users,
change roles, set temporary passwords and confirm deletions. New accounts and
accounts with a reset password must change it on their next sign-in. Creating a
user and their settings is atomic. Temporary passwords use the same policy
as replacement passwords. Resetting a password ends every session for that user.

The last administrator cannot be deleted or demoted. An administrator can
delete their own account when another administrator exists. Deletion then signs
them out. An account with export jobs can be deleted once its files and jobs are
removed.

The login page shows the default-password warning only to clients whose
effective IP address is `127.0.0.1` or `::1` after trusted-proxy handling.
Signed-in administrators can see it from any address. The warning appears
when startup found an admin whose password was still `admin` and that same account,
username and password are still present with the admin role. Changing or
resetting the password, renaming or deleting the account, or demoting it clears
the warning when no other matching account remains.

## Recover an administrator locally

Run this from a trusted host terminal with access to the running container:

```sh
docker compose exec immich-memories python -m app.reset_admin <username>
```

Replace `<username>` with the existing administrator's username. Host or
container access is the trust boundary for recovery. The command prints one
random temporary password to stdout, ends the account's sessions and requires a
password change at the next sign-in. Keep the terminal output private. The
command exits 0 on success, 1 for an unknown username or non-admin account, and
2 on a configuration or database error.

## Network exposure

The example `compose.yaml` publishes the UI on `127.0.0.1:8080` only. To reach it
from other devices, put a TLS-terminating reverse proxy in front of it, or use a VPN.
Do not port-forward the application to the internet. Reverse proxy headers
(`X-Forwarded-*`) are ignored unless the immediate proxy IP is trusted. Set
`IMMICH_MEMORIES_TRUSTED_PROXIES` to the proxy's address as seen by the app.
Permit direct access only from that proxy once remote access is enabled.

For nginx terminating TLS, keep the external Host (including a non-default port)
and overwrite the forwarded IP and scheme headers:

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

Use the proxy's actual IP in the trust setting, which can differ between a
host proxy and a container. HTTPS requests use Secure, HttpOnly, SameSite=Strict
cookies with a `__Host-` prefix. Loopback HTTP uses separate HttpOnly,
SameSite=Strict cookies so the first login works on the default deployment.

### Troubleshooting authentication

If forms return an empty 403 behind a TLS proxy, check the startup configuration
and server logs. An HTTPS Origin received by the app as HTTP logs one warning per
process. Configure `IMMICH_MEMORIES_TRUSTED_PROXIES` for the actual proxy IP,
preserve the external Host, and forward the HTTPS scheme.

Session activity is recorded at most once per minute by default. For shorter
idle timeouts, the refresh interval is half the idle timeout if that is less
than a minute. An idle session can expire up to one refresh interval earlier
than its most recent request would imply. Absolute expiry is unaffected.

A sustained attacker can saturate the global limit and temporarily block
logins and self-service account changes until the current window resets.

## Discovery result limit

`IMMICH_MEMORIES_DISCOVERY_MAX_RESULTS` sets the maximum kept photos per
search. It defaults to 2,000 and accepts integers from 1 to 10,000.
Individual calls may request a lower limit. Duplicate, excluded and
out-of-month assets do not fill result slots.

The service scans at most the greater of 25,000 rows or 12 times the
effective result limit, up to 120,000 rows. The floor gives selective
searches room to find matches. The page limit equals that row budget
divided by 250 and rounded up, so short or empty pages cannot cause
unbounded requests. Discovery reports which limit stopped the search.

## Resource limits

The example deployment limits the container to 2 CPUs, 1 GiB RAM and 256 processes,
with a read-only root filesystem and a 64 MiB `/tmp`. Export size and concurrency
limits will be added with the export feature.


## ZIP exports

The first export creates a 1920×1080 Fit profile if the user has no profiles.
Manage each user's frame profiles in **Export profiles** and EXIF choices
in **Metadata settings**. Capture time, camera make/model, and GPS are
disabled by default. Fit, Fill and Blur all preserve aspect ratio. When
the original is smaller than the selected frame, the export pads the image
to reach the frame dimensions without upscaling. When a JPEG can retain at
least twice the target dimensions, the decoder can reduce its resolution
before loading the full image into memory. Original-resolution exports still
decode the full source within the pixel limit.

Archives are private files under `IMMICH_MEMORIES_DATA_DIR/exports/` and expire
24 hours after the job is created. The job page shows progress, an estimated
size and any failed photos. `/exports` lists earlier exports. An entry stays
there until its owner deletes it, but the ZIP and the IDs of failed photos are
removed on expiry.
The process runs one conversion job at a time. Restarting the app marks queued
or interrupted work as failed. For a constrained host, lower the pixel limit
and ZIP byte limit in `.env` before starting Compose.
