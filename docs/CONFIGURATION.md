# Configuration

All settings are environment variables with the prefix `IMMICH_MEMORIES_`. Secrets
can be supplied as files (Docker secrets) through the matching `*_FILE` variable.
User preferences (selected people, profiles, theme, …) are stored in the application
database, not here.

## Settings implemented so far

| Variable | Default | Description |
|---|---|---|
| `IMMICH_MEMORIES_IMMICH_URL` | – | Base URL of Immich, e.g. `https://immich.example.lan`. `http`/`https` only; no credentials, query string or fragment. Trailing slash is removed. |
| `IMMICH_MEMORIES_IMMICH_API_KEY` | – | Immich API key. Prefer the `_FILE` variant. |
| `IMMICH_MEMORIES_IMMICH_API_KEY_FILE` | – | Path to a file containing the API key (e.g. `/run/secrets/immich_api_key`). Max 4 KiB. Cannot be combined with the variable above. |
| `IMMICH_MEMORIES_IMMICH_CA_BUNDLE` | – | CA bundle for an Immich server using a private CA. TLS verification cannot be disabled. |
| `IMMICH_MEMORIES_TIMEZONE` | `UTC` | IANA timezone (e.g. `Europe/Oslo`) used to decide the current month and year. |
| `IMMICH_MEMORIES_DATA_DIR` | `/data` | Writable directory for the database and exports. |

Invalid configuration stops the application at startup with an error that names the
setting but never echoes its value.

## Immich API key

Create the key in Immich under *Account settings → API keys* with only these
permissions (see [IMMICH_API.md](IMMICH_API.md)):

`user.read`, `person.read`, `asset.read`, `asset.view`, `asset.download`

Do not use a key with the `all` permission or an admin account's key.

## Network exposure

The example `compose.yaml` publishes the UI on `127.0.0.1:8080` only. To reach it
from other devices, put a TLS-terminating reverse proxy in front of it, or use a VPN.
Do not port-forward the application to the internet. Reverse proxy headers
(`X-Forwarded-*`) are **not** trusted by default; supported proxy configurations will
be documented together with authentication (issue #6).

## Resource limits

The example deployment limits the container to 2 CPUs, 1 GiB RAM and 256 processes,
with a read-only root filesystem and a 64 MiB `/tmp`. Export size and concurrency
limits will be added with the export feature.
