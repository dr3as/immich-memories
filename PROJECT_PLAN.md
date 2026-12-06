# Immich Memories – Project Plan

This is the authoritative project specification, written by the project owner.
Changes to scope, architecture or security requirements are proposed through a pull
request and recorded in [docs/DECISIONS.md](docs/DECISIONS.md).

Appendix A contains the specification review performed during project initialization
(open questions, contradictions and technical risks).

## 1. Project identity

- Project name: Immich Memories
- Repository name: immich-memories
- Docker container: immich-memories
- License: MIT
- Application language: English
- Documentation language: English
- Tagline: Rediscover your past. Relive your memories.

### Description

A privacy-first, self-hosted companion for Immich. Discover, curate and export your photo memories across years, months and people.

This is an independent community project and is not affiliated with or officially supported by Immich.

## 2. Project vision

Immich Memories helps users rediscover historical photos stored in Immich, select meaningful memories and export them for use outside Immich.

The initial use case is traditional digital picture frames that only support SD cards or USB storage and have no network connectivity.

The project owner wants to update an existing digital picture frame once a month with family photos taken during the same calendar month across previous years.

For example, in December 2026, the application should discover photos taken in December 2025, December 2024, December 2023 and earlier years.

At least one of the selected family members must be recognized in each photo.

The user must be able to review and curate the results before exporting them.

Both portrait and landscape images must be supported.

The application should remain useful beyond digital picture frames, allowing future memory-related functionality without requiring a complete architectural redesign.

## 3. Core principles

- Privacy first.
- Security by design.
- Self-hosted.
- Read-only Immich integration.
- No telemetry.
- No external cloud services.
- No external CDN dependencies.
- Simple installation using Docker Compose.
- Minimal resource consumption.
- Easy to maintain and contribute to.
- Support large Immich libraries.
- Prefer simplicity over unnecessary architectural complexity.
- Never modify the original photo library.

## 4. User workflow

The intended monthly workflow is:

1. Open the Immich Memories web interface.
2. Select a calendar month, defaulting to the current month.
3. Select one or more recognized people from Immich.
4. Optionally select a year range.
5. Choose whether to exclude the current year.
6. Search for matching photos.
7. Review the results in a responsive photo gallery.
8. Deselect unwanted photos.
9. Optionally permanently exclude unwanted photos from future searches.
10. Review duplicate and similar photo suggestions.
11. Choose an export profile.
12. Export the selected photos as a ZIP archive.
13. Extract the archive and copy the JPEG files onto an SD card or USB drive.

The application must not require direct access to the physical SD card.

## 5. Functional requirements

### Immich connection

- Configure an Immich server URL.
- Authenticate using an Immich API key.
- Support environment variables and Docker secrets.
- Provide a connection test.
- Detect the Immich server version where supported.
- Validate required API permissions.
- Provide meaningful error messages.
- Support documented Immich API operations only.
- Document supported Immich versions.

### Photo discovery

- Search by calendar month across multiple years.
- Default to the current month using a configurable timezone.
- Select one or multiple recognized people.
- Use OR logic for selected people.
- Allow configurable year ranges.
- Allow exclusion of the current year.
- Return images only, not videos.
- Exclude archived, hidden, deleted and trashed assets where applicable.
- Support API pagination.
- Deduplicate results using Immich asset IDs.
- Handle missing or invalid capture dates.
- Handle timezone differences and month boundaries correctly.
- Support large photo libraries without excessive resource consumption.

### Gallery and photo review

- Responsive thumbnail gallery.
- Lazy loading or pagination.
- Larger image preview.
- Display capture date and year.
- Display recognized people where available.
- Select or deselect individual photos.
- Select all.
- Deselect all.
- Filter selected and deselected photos.
- Sort by capture date.
- Support random ordering.
- Display selected photo count.
- Support keyboard navigation where practical.
- Preserve selection state during pagination.
- Support desktop, tablet and mobile layouts.
- Support light mode, dark mode and system preference.

### Exclusions

Implement two separate exclusion mechanisms:

1. Temporary deselection for the current export session.
2. Permanent exclusion from future searches.

Permanent exclusions must be persisted locally.

Users must be able to view and restore previously excluded photos.

Exclusions must never modify Immich assets.

Persist exclusions using stable asset identifiers and the relevant Immich instance identity.

### Duplicate detection

Implement duplicate detection in three stages:

1. Asset ID deduplication.
2. Exact duplicate detection using available checksums or content hashes.
3. Similar image detection using perceptual hashing.

Similar images should be presented as suggestions.

Never automatically remove visually similar images without user approval.

Allow users to retain multiple similar photos if desired.

### Image processing

Support common image formats, including:

- JPEG
- PNG
- HEIC
- HEIF
- WebP
- Other formats supported safely by the selected image processing libraries.

Export images as frame-compatible JPEG files.

Image processing must support:

- EXIF orientation correction.
- Portrait and landscape images.
- Configurable output resolution.
- Original resolution option.
- Configurable JPEG quality.
- Conversion to sRGB.
- Baseline JPEG encoding.
- Metadata removal by default.
- Optional metadata preservation per category (capture date/time, camera, GPS), chosen globally in Settings (ADR-0011).
- Safe handling of transparency.
- Configurable maximum image dimensions.
- Configurable resource limits.

Provide three resize modes:

**Fit:** Preserve the full photo and aspect ratio, adding background padding when necessary.

**Fill:** Fill the target dimensions using cropping.

**Blur fill:** Preserve the full photo while filling the surrounding space with a blurred version of the image.

Fit must be the default.

Never stretch images in a way that changes their aspect ratio.

### Frame profiles

Allow users to create, edit, delete and select named export profiles.

Each profile should contain:

- Profile name.
- Target width.
- Target height.
- JPEG quality.
- Resize mode.
- Background color where applicable.
- Maximum number of photos.
- Randomized file ordering preference.
- Edited or original version, default edited (ADR-0010).

Metadata preservation is a global setting, not part of the profile (ADR-0011).

Provide sensible example profiles for common resolutions:

- 800 × 480
- 800 × 600
- 1024 × 600
- 1024 × 768
- 1280 × 800
- 1920 × 1080
- Original resolution

Do not assume any particular profile is compatible with every digital picture frame.

### Export

- Export selected photos as a ZIP archive.
- Generate short, ASCII-compatible filenames.
- Support randomized filename ordering.
- Use a flat directory structure by default.
- Support configurable maximum photo count.
- Show estimated export size where practical.
- Display export progress.
- Allow cancellation.
- Report individual processing failures.
- Support partial export only when clearly communicated to the user.
- Maintain export history.
- Allow download of completed exports.
- Automatically remove expired exports.
- Clean up temporary files following failures and cancellation.
- Ensure concurrent exports cannot interfere with each other.

Example archive:

    immich-memories-december-2026.zip
      000001.jpg
      000002.jpg
      000003.jpg

Do not include manifests or additional metadata files in the archive by default, as some legacy photo frames may not handle them correctly.

### Settings

Persist application-owned settings locally, including:

- Selected people.
- Default year range.
- Exclude-current-year preference.
- Default export profile.
- Gallery preferences.
- Permanent exclusions.
- Theme preference.
- Metadata preservation per category; default strip all, GPS behind an explicit privacy warning (ADR-0011).
- Export retention period.
- Configured resource limits.

Secrets must not be stored alongside ordinary user preferences.

## 6. Proposed technical architecture

Use a modular monolithic architecture.

Suggested technologies:

- Backend: Python and FastAPI.
- Frontend: Jinja2, HTMX and CSS.
- HTTP client: HTTPX.
- Database: SQLite.
- Database migrations: Alembic or another documented migration mechanism.
- Image processing: Pillow.
- HEIC/HEIF support: pillow-heif.
- Perceptual hashing: ImageHash.
- Configuration: Pydantic Settings.
- Testing: Pytest and Playwright.
- Formatting and linting: Ruff.
- Static type checking: Mypy.
- Containerization: Docker.
- Orchestration: Docker Compose.
- CI/CD: GitHub Actions.
- Container registry: GitHub Container Registry.

These are proposed technology choices. Evaluate them during architecture design and document any deviations.

Avoid introducing React, Node.js build pipelines, Redis, Celery, Kubernetes or additional infrastructure unless a concrete requirement justifies the added complexity.

Keep the application maintainable by a single project owner.

### Application components

- Web interface.
- Application API.
- Authentication and authorization.
- Immich API client.
- Photo discovery service.
- Photo selection service.
- Exclusion service.
- Duplicate detection service.
- Image processing service.
- Export job manager.
- Persistent application database.
- Temporary export storage.

Immich must remain the source of truth for photos and photo metadata.

SQLite must only contain application-owned data.

Do not create a separate persistent copy of the entire Immich photo library.

## 7. Immich API integration

Before implementing the Immich client, consult the official API documentation and verify behavior against the intended supported Immich versions.

Documentation:

https://api.immich.app/

https://github.com/immich-app/immich

Required capabilities include:

- Server information.
- Connection validation.
- Listing recognized people.
- Metadata search.
- Asset information retrieval.
- Thumbnail retrieval.
- Asset download.

Do not assume that previously documented endpoint names, payloads or permissions remain unchanged.

Document the verified endpoints, request schemas, permissions and version compatibility in [docs/IMMICH_API.md](docs/IMMICH_API.md).

### Search logic

A valid result must satisfy:

    capture_month matches selected_month
    AND at least one selected person is present
    AND capture_year is within the selected range
    AND asset is an image
    AND asset is not excluded
    AND asset is not archived, hidden or deleted

If the Immich API requires multiple person IDs to be present in the same photo, implement OR logic by performing separate searches and merging the results.

Evaluate the most efficient documented search strategy.

Do not make one request per individual image unless necessary.

Handle:

- Pagination.
- Request timeouts.
- Connection failures.
- API authentication errors.
- Rate limiting.
- Unexpected response schemas.
- Removed assets.
- Missing thumbnails.
- API version differences.

Use bounded concurrency and retries with backoff.

Keep all Immich-specific implementation details inside a dedicated client layer.

### Read-only requirement

The application must never modify Immich data.

Note that a documented search operation may use HTTP POST while still being semantically read-only.

Enforce read-only behavior using an explicit allowlist of permitted API operations rather than relying exclusively on HTTP request methods.

## 8. Security requirements

Security is a primary requirement, not a future enhancement.

The project processes sensitive private family photos and must be designed accordingly.

### Threat model

Maintain [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) covering:

- Assets requiring protection.
- Trust boundaries.
- Authentication.
- API credentials.
- Browser-to-application communication.
- Application-to-Immich communication.
- Temporary storage.
- Export downloads.
- Untrusted image content.
- Supply chain risks.
- Container security.
- Abuse scenarios.
- Residual risks.

### Authentication and authorization

- Require authentication by default.
- Use secure session management.
- Use appropriate password hashing if local passwords are implemented.
- Protect all photo, thumbnail, settings and export endpoints.
- Implement CSRF protection.
- Prevent session fixation.
- Rate-limit authentication attempts.
- Do not trust arbitrary reverse proxy authentication headers.
- Document supported reverse proxy configurations.
- Prevent unauthorized access to existing export files.

### API credentials

- Use the minimum required Immich API permissions.
- Never require Immich administrator permissions unless an unavoidable requirement has been explicitly approved.
- Never expose the API key to the browser.
- Never include secrets in logs or error responses.
- Support Docker secrets.
- Never commit secrets.
- Do not store API keys in browser local storage.
- Do not silently disable TLS certificate verification.

### SSRF prevention

Immich is commonly hosted on private networks.

Support legitimate private network Immich servers without allowing arbitrary server-side requests.

- Treat the configured Immich URL as an administrator-controlled setting.
- Restrict outbound requests to the configured server.
- Validate URL schemes and destinations.
- Do not accept arbitrary asset URLs from browser input.
- Prevent credential forwarding to unexpected destinations.
- Disable or strictly validate redirects.
- Consider DNS rebinding and address validation.
- Document the chosen trust model.

### Web application security

- Input validation.
- Output encoding.
- Content Security Policy.
- CSRF protection.
- Secure cookies.
- Appropriate security headers.
- Protection against path traversal.
- Protection against IDOR.
- Parameterized database queries.
- Safe error handling.
- Strict validation of file and asset identifiers.

### Image processing security

Treat image files and their metadata as untrusted input.

- Enforce maximum download sizes.
- Enforce maximum decoded pixel counts.
- Prevent decompression bomb attacks.
- Limit memory and CPU usage.
- Handle malformed and corrupt files safely.
- Validate supported image formats.
- Maintain patched image processing dependencies.
- Evaluate isolation of image processing workers.
- Avoid executing external image conversion commands unless necessary and explicitly reviewed.

### Export security

- Use server-generated filenames.
- Use isolated export job directories.
- Prevent filesystem path traversal.
- Apply disk quotas and export size limits.
- Limit concurrent jobs.
- Prevent unauthorized export downloads.
- Remove temporary files after completion, cancellation or failure.
- Apply configurable export expiration.
- Remove EXIF and GPS information by default.
- Prevent caching of private responses where inappropriate.

### Container security

- Run as a non-root user.
- Use a minimal base image.
- Pin and maintain dependencies.
- Drop unnecessary Linux capabilities.
- Enable no-new-privileges.
- Support a read-only root filesystem.
- Use dedicated writable volumes.
- Never require privileged mode.
- Never mount the Docker socket.
- Document CPU, memory and storage limits.
- Bind to localhost by default in the example deployment.

### Privacy

- No analytics.
- No telemetry.
- No third-party tracking.
- No external image processing services.
- No external fonts or scripts loaded by the browser.
- No real family photos in tests or documentation.
- No sensitive metadata in logs.
- No unnecessary persistent image cache.

## 9. Repository structure

Target structure. Adjust where necessary and document architectural decisions.
Files and folders are created when they get real content, not as empty placeholders.

    immich-memories/
      .github/
        workflows/
          ci.yml
          security.yml
          release.yml
        ISSUE_TEMPLATE/
        pull_request_template.md
      app/
        main.py
        config.py
        api/
        core/
        services/
          immich.py
          search.py
          selection.py
          exclusions.py
          duplicates.py
          image_processor.py
          export.py
        models/
        database/
        templates/
        static/
      tests/
        unit/
        integration/
        security/
        e2e/
        fixtures/
      docs/
        ARCHITECTURE.md
        THREAT_MODEL.md
        IMMICH_API.md
        CONFIGURATION.md
        FRAME_COMPATIBILITY.md
        ROADMAP.md
        DEVELOPMENT.md
        DECISIONS.md
        HANDOFF.md
      AGENTS.md
      CLAUDE.md
      PROJECT_PLAN.md
      README.md
      SECURITY.md
      CONTRIBUTING.md
      CHANGELOG.md
      LICENSE
      Dockerfile
      compose.yaml
      pyproject.toml
      .env.example
      .gitignore
      .dockerignore

Avoid creating unnecessary empty modules or placeholder implementations.

## 10. Testing requirements

Use synthetic or openly licensed test images only.

### Unit tests

- Month filtering.
- Year range handling.
- Current-year exclusion.
- Month boundaries.
- Leap years.
- Timezone handling.
- Person OR filtering.
- Asset deduplication.
- Permanent exclusions.
- Configuration validation.
- Image orientation.
- Image resizing.
- JPEG conversion.
- Metadata removal.
- Safe filenames.
- Export limits.

### Integration tests

- Immich API client using mocked responses.
- Pagination.
- Authentication failures.
- Connection timeouts.
- Unexpected API responses.
- Missing assets.
- Corrupt image downloads.
- SQLite persistence.
- Database migrations.
- Export creation.
- Export cancellation.
- Export expiration.
- Application restart during an export.

### Security regression tests

- Unauthorized access.
- IDOR.
- Path traversal.
- SSRF attempts.
- Unexpected redirects.
- CSRF.
- Malformed inputs.
- Oversized images.
- Decompression bombs.
- Export resource exhaustion.
- Credential leakage.
- Unauthorized Immich API operations.

### End-to-end tests

- Configure application.
- Authenticate.
- Select month and people.
- Discover photos.
- Review photos.
- Deselect photos.
- Permanently exclude photos.
- Restore exclusions.
- Select export profile.
- Generate ZIP.
- Download ZIP.

The tests must not require access to the project owner's private Immich instance.

A separate, explicitly configured integration environment may be used for live compatibility testing.

## 11. CI/CD requirements

Use GitHub Actions for automated checks.

Include:

- Ruff linting.
- Ruff formatting validation.
- Mypy.
- Pytest.
- Playwright where appropriate.
- Dependency vulnerability scanning.
- Secret scanning using Gitleaks or equivalent.
- Container vulnerability scanning using Trivy or equivalent.
- Static security analysis.
- Docker build validation.
- Software bill of materials generation.
- Container image publishing to GHCR.
- Versioned releases.

Use least-privilege GitHub Actions permissions.

Pin third-party GitHub Actions to verified commit SHAs.

Do not expose publishing credentials to untrusted pull requests.

Enable Dependabot or an equivalent dependency maintenance mechanism.

Support amd64 and arm64 container images where practical.

Document how vulnerability findings are triaged.

Never suppress security findings without a documented reason.

## 12. Development roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md) for the milestone breakdown (v0.1.0 – v1.0.0)
and the future-functionality backlog. Security reviews and automated tests are
performed throughout all milestones.

## 13. GitHub issue backlog

Issues are tracked on GitHub with descriptions, acceptance criteria, dependencies,
labels and milestones. Check existing issues before creating new ones.

Labels: `enhancement`, `bug`, `security`, `privacy`, `documentation`, `backend`,
`frontend`, `testing`, `infrastructure`, `performance`, `good first issue`, `blocked`,
`priority:P0`, `priority:P1`, `priority:P2`.

## 14. Future functionality

Kept in the roadmap but outside the initial release scope. Do not implement these
features prematurely. The list is maintained in [docs/ROADMAP.md](docs/ROADMAP.md).

## 15. Collaboration between Claude and Codex

Both agents follow [AGENTS.md](AGENTS.md). [CLAUDE.md](CLAUDE.md) references AGENTS.md
rather than duplicating it. Handoffs are recorded in
[docs/HANDOFF.md](docs/HANDOFF.md) and architectural decisions in
[docs/DECISIONS.md](docs/DECISIONS.md).

The project owner makes final decisions and approves merges.

## 16. Definition of done

A feature is only complete when:

- Its acceptance criteria are satisfied.
- Relevant tests have been added.
- Existing tests pass.
- Linting and type checking pass.
- Security and privacy implications have been evaluated.
- Documentation is updated.
- Known limitations are documented.
- The related issue is referenced.
- The pull request is ready for independent review.

---

## Appendix A – Specification review (2026-12-06)

Performed during project initialization. Owner decisions taken on 2026-12-06 are
marked **Decided** and recorded as ADRs in docs/DECISIONS.md; remaining items are
proposals that apply unless the owner says otherwise.

### A.1 Contradictions and ambiguities

1. **"Capture month" vs. Immich's date fields.** Immich's search filter `takenAt`
   compares against `fileCreatedAt` (a UTC instant), while the human notion of "taken
   in December" is the local wall-clock time stored in `localDateTime`. A photo taken
   at 00:30 on 1 January in Oslo has a UTC timestamp in December.
   *Proposal:* query a UTC window widened by ±14 hours per year, then filter on
   `localDateTime` month in the application. The configured timezone is only used to
   determine "the current month", not to reinterpret capture times. (ADR-0004)
2. **"Exclude hidden" is ambiguous.** Immich has hidden *assets*
   (`visibility = hidden`, e.g. live-photo video parts) and hidden *people*.
   *Proposal:* exclude assets whose visibility is not `timeline`; list hidden people
   only if the user asks to show them.
3. **Locked folder.** Not mentioned in the spec. Immich excludes locked assets from
   search for non-elevated sessions, and API-key requests are never elevated, so
   they cannot appear. The explicit `visibility = timeline` filter keeps it that way
   and also excludes archived and hidden assets.
4. **Partner-shared photos.** Immich search includes partner assets by default.
   **Decided 2026-12-06 (ADR-0009):** partner photos are included. Only partners
   shown in the key owner's timeline are searched, and a partner photo only matches
   if its face is linked to a selected person (see docs/IMMICH_API.md).
5. **"Earlier years" lower bound.** *Proposal:* default range is "all years" with the
   current year excluded by default, matching the December 2026 example.
6. **Authentication model** is not specified (local password? single user?).
   **Decided 2026-12-06 (ADR-0006):** local accounts; default login `admin`/`admin`
   which can be changed; additional users can be created; the password must be
   changed at first login before anything else is accessible.
7. **Metadata preservation vs. privacy.** "Optional metadata preservation" could
   re-introduce GPS data. **Decided 2026-12-06 (ADR-0011):** the user chooses in
   Settings which metadata to keep; default is to strip all metadata.
8. **Export retention and "no unnecessary persistent image cache".** Exports are
   necessarily persistent until downloaded. *Proposal:* default retention 7 days,
   finished ZIPs only; intermediate files live in a per-job temp directory.
9. **Stacks and live photos.** Not specified. In Immich 3.4.2 `withStacked: false`
   drops *every* asset that belongs to a stack (it filters `stackId IS NULL`), so it
   cannot be used to mean "primary only". *Proposal:* include stacked assets and let
   duplicate detection suggest removing siblings; ignore live-photo video parts (they
   are `VIDEO` and `hidden`, so the image/timeline filters already exclude them).
10. **Edited assets.** Immich 3.x has `isEdited` and an `edited` query parameter for
    downloads. **Decided 2026-12-06 (ADR-0010):** the user chooses edited or
    original; default is the edited version when one exists.

### A.2 Missing requirements

- First-run experience and admin password recovery.
- Behaviour when the Immich API key is revoked or permissions change at runtime.
- Maximum result count per search (protects memory on very large libraries).
- Backup and restore of the application database (exclusions, profiles).
- Logging policy (levels, retention, what may be logged).
- Accessibility target (proposal: WCAG 2.2 AA for the core workflow).
- Which Immich versions are supported (proposal in ADR-0005).

### A.3 Technical risks

| Risk | Impact | Mitigation |
|---|---|---|
| Immich API changes quickly (e.g. 3.x deprecated most top-level search fields in favour of `filter`) | Search breaks after an Immich upgrade | All Immich details in one client module; version check at startup; contract tests against recorded fixtures per supported version |
| Decompression bombs / malicious HEIC | Memory exhaustion, RCE via libheif/libjpeg bugs | Pixel and byte limits before decode, processing in a resource-limited subprocess, Dependabot + Trivy for native libs |
| Large libraries (100k+ assets) | Slow searches, high memory | Server-side filters, cursor pagination, streaming processing, result cap |
| Perceptual hashing cost | Needs image bytes for every candidate | Hash Immich thumbnails (small) instead of originals; cache hashes by asset ID + checksum in SQLite |
| Picture-frame quirks (FAT32, filename length, progressive JPEG, EXIF orientation ignored) | Images do not show or are rotated | Baseline JPEG, pixels rotated physically, 8.3-compatible names, docs/FRAME_COMPATIBILITY.md |
| ARM builds of pillow-heif | Missing wheels on arm64 | Verify wheels in CI on both architectures before v0.4.0 |
| Single maintainer | Bus factor | Small dependency set, ADRs, HANDOFF.md |

## Appendix B – Initial assignment

The initial agent assignment (inspect repository, review specification, verify the
Immich API, create the documentation set, minimal development environment, CI,
issues and an initialization pull request without merging it) was completed on
2026-12-06. Its outcome is recorded in [docs/HANDOFF.md](docs/HANDOFF.md).
