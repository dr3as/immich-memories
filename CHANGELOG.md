# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the
project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Project plan, architecture, threat model, Immich API notes, roadmap and agent
  instructions.
- Validated configuration with Docker secrets support.
- FastAPI application skeleton with security headers and health check.
- Hardened Dockerfile and example Compose deployment.
- CI (Ruff, Mypy, Pytest, Docker build) and security workflows (Gitleaks,
  pip-audit, Bandit, Trivy, SBOM); Dependabot.
- Read-only async Immich client with version checks, cursor and people pagination,
  bounded retries, and a configurable size limit for streamed media.
- Private SQLite persistence with the initial application schema, automatic
  startup migrations, and retained backups before non-empty upgrades.
- Immich connection and permission diagnostics, a container CLI, and account
  identity checks that preserve the saved identity on mismatch.
- Local account sign-in, password changes, revocable sessions, and default-deny
  access to application routes.
- Administrator user management, default-password warnings and a local
  administrator recovery command.
- Bounded historical month discovery with an Immich identity check, multiple
  selected people and per-user permanent exclusions.
- Per-user people selection with a private thumbnail proxy and notices for
  saved people who are no longer available.
- Configurable discovery result limit and separate explanations for result,
  scan and page limits.
- Shared Immich connection pool and identity refresh, plus in-page errors
  for people selection saves.
- Server-rendered search and photo review with per-user runs, selection,
  stable sorting and scoped thumbnail and preview requests.
- Chromium end-to-end coverage for login, people selection, search and review,
  including a mobile layout check and CI traces on failure.
- Permanent per-user photo exclusions with restore.
- Frame profiles, metadata preferences, and baseline JPEG ZIP exports with
  progress, private downloads and automatic expiry.
- Export history with sizes and deletion, plus a progress bar and estimated ZIP
  size for running exports.
- Docker Compose quick start for the MVP.
