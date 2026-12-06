# Immich Memories

> Rediscover your past. Relive your memories.

A privacy-first, self-hosted companion for [Immich](https://immich.app/). Discover, curate and export your photo memories across years, months and people.

> [!IMPORTANT]
> **Immich Memories is an independent community project.** It is not an official Immich application and is not affiliated with, endorsed by or supported by the Immich project or its maintainers. "Immich" is used only to describe compatibility.

> [!WARNING]
> **Early development.** Nothing is usable yet. See the [roadmap](docs/ROADMAP.md).

## What it will do

Every month, find the photos taken in that same month in previous years in which
your chosen family members appear, let you review and pick the ones you like, and
export them as a ZIP of frame-friendly JPEGs, ready for an SD card or USB stick for
an offline digital picture frame.

- Search by calendar month across years, for one or more recognised people.
- Review in a responsive gallery; deselect or permanently exclude photos.
- Duplicate and near-duplicate suggestions.
- Export profiles per frame resolution (fit, fill or blur-fill; never stretched).
- EXIF and GPS removed by default.

## Principles

- **Read-only.** Never modifies your Immich library; uses a restricted API key.
- **Private.** No telemetry, no cloud services, no CDNs. Everything runs on your hardware.
- **Secure by design.** Authentication by default, hardened container, threat model
  in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).
- **Simple.** One container, Docker Compose, SQLite.

## Docker

The project is distributed as a Docker container named `immich-memories`
(`ghcr.io/dr3as/immich-memories`, published from v0.1.0). Configuration is
described in [docs/CONFIGURATION.md](docs/CONFIGURATION.md); an example deployment
is in [compose.yaml](compose.yaml).

Requires Immich **3.2.0 or newer** (proposed, see [docs/IMMICH_API.md](docs/IMMICH_API.md)).

## Documentation

| Document | Contents |
|---|---|
| [PROJECT_PLAN.md](PROJECT_PLAN.md) | Full specification |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components and design |
| [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) | Security analysis |
| [docs/IMMICH_API.md](docs/IMMICH_API.md) | Verified Immich endpoints and permissions |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Settings |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Developer setup |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Architecture decisions |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Milestones and future ideas |

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately as described
in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
