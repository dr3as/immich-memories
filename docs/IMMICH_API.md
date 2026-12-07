# Immich API integration

Status: **verified against the published OpenAPI specifications and server source code
of Immich v3.2.0, v3.3.0, v3.4.0 and v3.4.2** (`open-api/immich-openapi-specs.json`,
`server/src/utils/database.ts`, `server/src/utils/search-filter.ts` and
`server/src/services/search.service.ts`, read on 2026-12-06; findings
cross-checked in the review of PR #25).
**Not yet verified against a running Immich server.** Live verification is tracked in
#22.

Official references: <https://api.immich.app/> and
<https://github.com/immich-app/immich>.

## Version compatibility

| Immich version | `/search/metadata` `filter` object | `ServerVersionResponseDto` | Notes |
|---|---|---|---|
| ≤ 3.1.x | not available | – | Unsupported. Legacy `personIds` means **all** listed people (AND). |
| 3.2.0 – 3.3.x | available | `major`, `minor`, `patch`, `prerelease` | Legacy top-level search fields `deprecated`. |
| 3.4.0 – 3.4.2 | available | adds required `featureLevel` | |

**Decision (ADR-0005, accepted):** support Immich **≥ 3.2.0** only and use
the `filter` API exclusively.

Version detection: `GET /api/server/version` (no authentication). `featureLevel` is
**version-dependent**: the response model must treat it as optional, and the
contract tests (#4) need a v3.2.0 fixture without it. The application refuses to
search against an unsupported version and says so in the connection test.

## Authentication

- `GET /api/server/ping` and `GET /api/server/version` are public and are called
  **without** the key.
- Every other request carries the header `x-api-key: <key>`.
- The key is created by the user in Immich (*Account settings → API keys*) with only
  the permissions listed below.
- The key never leaves the backend (see `docs/THREAT_MODEL.md`).
- API-key authentication never has an elevated session, which matters for locked
  assets (see below).

## Operation allowlist

The Immich client may call **only** the operations below. Anything else is rejected
inside the client before a request is made. The allowlist is keyed by
`(method, path template)`, not by HTTP method, because search is a read-only `POST`.
Redirects are never followed.

| Purpose | Method and path | operationId | Required permission | Auth |
|---|---|---|---|---|
| Liveness | `GET /api/server/ping` | `pingServer` | – | none |
| Version detection | `GET /api/server/version` | `getServerVersion` | – | none |
| Validate key + list its permissions | `GET /api/api-keys/me` | `getMyApiKey` | – (any valid key) | key |
| Identify user/instance | `GET /api/users/me` | `getMyUser` | `user.read` | key |
| List people | `GET /api/people` | `getAllPeople` | `person.read` | key |
| Person thumbnail | `GET /api/people/{id}/thumbnail` | `getPersonThumbnail` | `person.read` | key |
| Metadata search | `POST /api/search/metadata` | `searchAssets` | `asset.read` | key |
| Asset details | `GET /api/assets/{id}` | `getAssetInfo` | `asset.read` | key |
| Gallery thumbnail / preview | `GET /api/assets/{id}/thumbnail?size=thumbnail\|preview` | `viewAsset` | `asset.view` | key |
| Original or edited download | `GET /api/assets/{id}/original` | `downloadAsset` | `asset.download` | key |

**Minimum API key permissions:** `user.read`, `person.read`, `asset.read`,
`asset.view`, `asset.download`. No admin permissions. Do **not** use a key with the
`all` permission; the connection test warns if it detects one.

`GET /api/api-keys/me` returns `permissions: Permission[]`, which allows the
connection test to compare granted permissions with the list above without trial
requests.

## Connection check

The check validates configuration, then calls ping, version, API key info and
current user in that order. Ping and version are keyless. The first blocking
failure stops the check. An `all` key grants the required permissions and
produces a warning. Extra scopes, an Immich administrator account and plain
HTTP also produce warnings. For the administrator check, `/users/me` returns
`UserAdminResponseDto.isAdmin` in [v3.2.0][api32] and [v3.4.2][api34].

A successful check, including a warning result, records the Immich user UUID
and version in the instance row. A different UUID leaves that row unchanged
and returns an error. Before searching, discovery (#9) must verify the current
UUID through `/users/me` against the saved instance row. Searches require a
verified match regardless of the startup report. See ADR-0014.

[api32]: https://github.com/immich-app/immich/blob/v3.2.0/open-api/immich-openapi-specs.json
[api34]: https://github.com/immich-app/immich/blob/v3.4.2/open-api/immich-openapi-specs.json

## Client usage

`app.services.immich.ImmichClient` takes validated Settings and is an async
context manager. `server_version()` fetches the version and returns a
`supported` property. `iter_search_pages(SearchFilter(...))` checks the version
before pagination and yields validated asset pages. The client reuses the latest
version result for 60 seconds before checking again. Pass people and increasing
date windows (`gte < lt`) in the filter. The client supplies the image, timeline
and non-trashed predicates. `people()` returns an individual page, while
`iter_people()` follows the pagination flags.

The client uses a verified TLS context, an optional private CA and no ambient
proxy configuration. Each client allows up to four simultaneous requests. JSON
requests have a 45-second deadline per attempt and media requests have a
five-minute deadline per attempt. Both use a 15-second per-read timeout.
Up to three attempts are made for transport errors, timeouts, 429 and 502–504,
with exponential backoff, jitter and a 15-second cap on Retry-After. Unsupported
protocol, proxy and TLS errors fail immediately. No redirects are followed. Error
messages use the status or schema type without including upstream response data.

Media reads check the byte limit incrementally and expose bytes only after the
response finishes successfully. A failed attempt cannot expose partial media.
See [CONFIGURATION.md](CONFIGURATION.md) for the limit. The client asks for
identity encoding and refuses compressed responses, so content decoding cannot
expand the buffered body past the limit. JSON responses have a 16 MiB limit.

## Search strategy

### Request

One request per search (plus pagination), using `filter.or` to express the
"same month across many years" condition. Example with synthetic v4 UUIDs:

```json
POST /api/search/metadata
{
  "size": 1000,
  "withPeople": true,
  "withExif": false,
  "orderBy": { "field": "localDateTime", "direction": "desc" },
  "filter": {
    "type": { "eq": "IMAGE" },
    "visibility": { "eq": "timeline" },
    "trashedAt": { "eq": null },
    "personIds": { "any": ["3f2b8c1e-5d4a-4b7e-9c2f-1a6d8e0b4c71", "a9e04d6b-2c3f-4e18-8b5a-7d1c9f3e2a60"] },
    "or": [
      { "takenAt": { "gte": "2025-11-30T10:00:00.000Z", "lt": "2026-01-01T14:00:00.000Z" } },
      { "takenAt": { "gte": "2024-11-30T10:00:00.000Z", "lt": "2025-01-01T14:00:00.000Z" } }
    ]
  }
}
```

The response is `SearchResponseDto`; assets are in `assets.items` and the next page
token in `assets.nextCursor`. `nextCursor` is **required but nullable** (3.2.0 and
3.4.2): `null` ends pagination, while a **missing** `nextCursor` is a schema error
and must fail the search rather than silently truncate results. Follow-up pages send
the same body plus `"cursor": "<assets.nextCursor>"`. `size` is 1–1000
(default 250). Contract tests (#4) cover both cases.

Each item of `filter.or` is a flat `SearchFilterBranch`. The application models
only its `takenAt` field. Nested `or` is invalid.

### Why each filter is set explicitly

Verified in `searchAssetBuilder` and `applyLockedVisibilityPolicy` (v3.2.0 and
v3.4.2):

| Requirement | Filter | Behaviour if omitted |
|---|---|---|
| Images only | `type.eq = IMAGE` | all types, including videos |
| Not archived / hidden | `visibility.eq = timeline` | archived and hidden assets are returned |
| Not locked | (covered by `visibility.eq = timeline`) | the service adds `visibility != locked` for non-elevated sessions (always the case for API keys); a filter that could match `locked` is rejected with 401 |
| Not trashed | `trashedAt.eq = null` | trashed assets are returned |
| At least one person (OR) | `personIds.any` | – (`all` = AND, `none` = exclude) |

### Partner photos (ADR-0009)

Search covers the key owner's assets plus assets of partners that **the key owner
has enabled in their timeline** (`timelineEnabled: true` in `search.service.ts`).
Partners not shown in the timeline are not searched.

The person filter matches through **visible faces assigned to the selected person
group** (`asset_face.personGroupId`). A partner's photo therefore only matches if
its face is linked to a person the key owner selected (for example a shared person).
Discovery keeps partner-owned assets returned by Immich. Synthetic fixtures in
#9 exercise that behavior. The timeline setting and linked-face rules are
server behavior and will be checked against a live server in #22.

### Month and timezone handling

- `takenAt` is compared with `asset.fileCreatedAt` (UTC instant); `trashedAt` maps
  to `asset.deletedAt`.
- `localDateTime` is the capture wall-clock time from EXIF, stored as if it were UTC.
- Month membership is decided on `localDateTime`. The server-side `takenAt` window is
  widened by 14 hours on each side (the maximum UTC offset) so no candidate is lost.
  The application then keeps only items whose `localDateTime` **year and month** match
  one of the requested year/month pairs (a widened window can pull in the last
  hours of the previous year).
- `AssetResponseDto.localDateTime` is required and non-nullable in 3.2.0–3.4.x.
  A missing or null date fails client validation. Discovery counts otherwise
  valid capture wall times before 1900 or later than the current UTC clock plus
  14 hours as skipped for an unusable capture date.
- The configured `IMMICH_MEMORIES_TIMEZONE` only determines the default "current
  month" and the current year.
- Discovery accepts up to 25 selected people. The default range begins at
  1900 and excludes the current year. It is capped at 200 year branches
  (ADR-0017).
- Discovery requests newest-first pages with a configurable result cap
  and derived scan and page budgets. The report identifies which limit
  stopped the run. Its counters cover the rows it inspected.

### Response fields used

From `AssetResponseDto`.

Three kinds of fields, modelled differently:

- **Required, non-null:** `id`, `type`, `visibility`, `isTrashed`, `localDateTime`,
  `fileCreatedAt`, `checksum` (base64 SHA-1, used for exact duplicate detection),
  `isEdited`, `ownerId`.
- **Required but nullable** (key must be present, value may be `null`): `width`,
  `height`, `duration` (integer milliseconds), `thumbhash`.
- **Optional** (key may be absent): `originalMimeType`, `people` (only with
  `withPeople: true`), `duplicateId` (Immich's own duplicate grouping, may be used as
  a hint), `stack`.

In `SearchAssetResponseDto`, `nextCursor` (and the deprecated `nextPage`) are
required but nullable.

The client validates responses with Pydantic models that ignore unknown fields
and fail clearly on missing required ones.

### People

`GET /api/people?size=1000&page=N&withHidden=false` → `PeopleResponseDto` with
required `people`, `total`, `hidden` and optional `hasNextPage` (treat absent as
"no more pages" only when `people` is shorter than `size`). Only named, non-hidden
people are offered by default. The application verifies the saved Immich
account before it lists people or retrieves a person thumbnail, reusing a
successful match for up to 60 seconds. The directory
scans up to 2,000 entries and offers an explicit option to include unnamed
people. The thumbnail proxy accepts JPEG, PNG and WebP from the existing
allowlisted operation, subject to the configured media byte limit.

### Thumbnails and downloads

- Gallery: `GET /api/assets/{id}/thumbnail` with `size=thumbnail` or `size=preview`
  only, proxied through the backend and never fetched by the browser directly.
  The proxy checks that the asset belongs to the current user's active review
  run and accepts only JPEG, PNG and WebP within the configured byte limit.
  `size=fullsize` is **not used**: the spec says it may redirect to `downloadAsset`,
  which conflicts with the no-redirect policy and needs a different permission.
- Export input: `GET /api/assets/{id}/original`. Callers pass `edited` explicitly
  to `download_original()` and use `True` for the edited version, the export
  default in ADR-0010.
- Asset IDs are validated as UUIDs before they are placed in a path.

## Known pitfalls

- `withStacked: false` removes **all** stacked assets (filters `stackId IS NULL`),
  not just the non-primary ones.
- Legacy fields still accepted in 3.2–3.4 are deprecated and may be removed.
- `GET /api/server/features` is deprecated.

## Re-verification checklist (per supported Immich release)

1. Download `open-api/immich-openapi-specs.json` for the release tag.
2. Diff the operations in the allowlist (path, method, permission, parameters).
3. Diff `MetadataSearchDto`, `SearchFilter`, `SearchResponseDto`, `AssetResponseDto`,
   `PeopleResponseDto`, `ServerVersionResponseDto` (required vs optional fields).
4. Check `searchAssetBuilder`, `applyLockedVisibilityPolicy` and the partner lookup in
   `search.service.ts` for behaviour changes.
5. Run the contract tests against recorded fixtures for that version.
6. Update the tables above and `CHANGELOG.md`.
