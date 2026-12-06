# Roadmap

Each milestone exists as a GitHub milestone with linked issues. Security reviews and
automated tests are performed throughout all milestones, not only in v0.5.0.

## v0.1.0 – Foundation

- Project structure.
- Architecture documentation.
- Threat model.
- Development environment.
- Application configuration.
- Authentication foundation.
- SQLite persistence.
- Immich API client.
- Connection validation.
- CI foundation.

## v0.2.0 – Discovery

- People discovery.
- Person selection.
- Month-based historical search.
- Year range filtering.
- Current-year exclusion.
- Pagination.
- Asset ID deduplication.
- Search validation and error handling.

## v0.3.0 – Photo review

- Responsive gallery.
- Thumbnails.
- Full image preview.
- Photo selection.
- Temporary deselection.
- Permanent exclusions.
- Restore exclusions.
- Duplicate detection.
- Persistent gallery preferences.

## v0.4.0 – Frame export

- JPEG conversion.
- HEIC support.
- Orientation correction.
- Resize modes.
- Export profiles.
- ZIP generation.
- File ordering.
- Metadata removal.
- Progress reporting.
- Export cancellation.

## v0.5.0 – Hardening

- Comprehensive security review.
- Performance testing.
- Large library testing.
- Resource limits.
- Export history.
- Export retention and cleanup.
- Failure recovery.
- Immich version compatibility.
- Legacy picture frame compatibility testing.

## v1.0.0 – Public release

- Complete documentation.
- Installation guide.
- Screenshots using synthetic images.
- Versioned Docker images.
- Release notes.
- Contribution guidelines.
- Security disclosure policy.
- Stable configuration.
- Verified acceptance criteria.

## Future functionality (out of scope for v1.0.0)

Do not implement these prematurely; the architecture should simply not rule them out.

- Multiple Immich servers.
- Multiple independent user profiles.
- Family-specific memory collections.
- Birthday and anniversary memories.
- Christmas and seasonal themes.
- Custom date range collections.
- Export directly to local folders.
- SMB or NAS export.
- Scheduled exports.
- Home Assistant integration.
- Webhooks.
- Monthly reminders.
- Smart photo selection.
- Best-photo suggestions for burst sequences.
- Optional date and location overlays.
- Internationalization.
- Optional digital slideshow functionality.
