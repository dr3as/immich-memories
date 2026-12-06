# Immich API integration

Status: **verified against the published OpenAPI specification and server source code
of Immich v3.4.2** (`open-api/immich-openapi-specs.json` and
`server/src/utils/database.ts` at tag `v3.4.2`, read on 2026-12-06).
**Not yet verified against a running Immich server.** Live verification is tracked in
the issue "Document supported Immich versions".

Official references: <https://api.immich.app/> and
<https://github.com/immich-app/immich>.

## Version compatibility

| Immich version | `/search/metadata` `filter` object | Notes |
|---|---|---|
| ≤ 3.1.x | not available | Only legacy top-level fields. Legacy `personIds` means **all** listed people must be present (AND). |
| 3.2.0 – 3.4.2 | available | Legacy top-level fields marked `deprecated`. `filter.personIds.any` gives native OR. Cursor pagination via `cursor` / `nextCursor`. |

**Proposal (ADR-0005, decision needed):** support Immich **≥ 3.2.0** only and use
the `filter` API exclusively. Supporting older versions would require a second
search implementation with one request per person.

Version detection: `GET /api/server/version` (no authentication) returns
`major`, `minor`, `patch`, `prerelease` and `featureLevel`. The application refuses to
search against an unsupported version and says so in the connection test.

## Authentication

- Header `x-api-key: <key>` on every request.
- The key is created by the user in Immich (*Account settings → API keys*) with only
  the permissions listed below.
- The key never leaves the backend (see `docs/THREAT_MODEL.md`).

## Operation allowlist

The Immich client may call **only** the operations below. Anything else is rejected
inside the client before a request is made. The allowlist is keyed by
`(method, path template)`, not by HTTP method, because search is a read-only `POST`.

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
| Thumbnail / preview | `GET /api/assets/{id}/thumbnail` | `viewAsset` | `asset.view` | key |
| Original download | `GET /api/assets/{id}/original` | `downloadAsset` | `asset.download` | key |

**Minimum API key permissions:** `user.read`, `person.read`, `asset.read`,
`asset.view`, `asset.download`. No admin permissions. Do **not** use a key with the
`all` permission; the connection test warns if it detects one.

`GET /api/api-keys/me` returns `permissions: Permission[]`, which allows the
connection test to compare granted permissions with the list above without trial
requests.

## Search strategy

### Request

One request per search (plus pagination), using `filter.or` to express the
"same month across many years" condition:

```json
POST /api/search/metadata
{
  "size": 1000,
  "withPeople": true,
  "withExif": false,
  "orderBy": { "field": "localDateTime", "direction": "asc" },
  "filter": {
    "type": { "eq": "IMAGE" },
    "visibility": { "eq": "timeline" },
    "trashedAt": { "eq": null },
    "personIds": { "any": ["<person-uuid-1>", "<person-uuid-2>"] },
    "or": [
      { "takenAt": { "gte": "2025-11-30T10:00:00.000Z", "lt": "2026-01-01T14:00:00.000Z" } },
      { "takenAt": { "gte": "2024-11-30T10:00:00.000Z", "lt": "2025-01-01T14:00:00.000Z" } }
    ]
  }
}
```

Follow-up pages send the same body plus `"cursor": "<nextCursor>"` until
`nextCursor` is null. `size` is 1–1000 (default 250).

### Why each filter is set explicitly

Verified in `searchAssetBuilder` (v3.4.2). The `filter`-based search applies **no**
default exclusions apart from other users' locked assets:

| Requirement | Filter | Default if omitted |
|---|---|---|
| Images only | `type.eq = IMAGE` | all types, including videos |
| Not archived / hidden / locked | `visibility.eq = timeline` | archive, hidden **and the user's own locked assets** are returned |
| Not trashed | `trashedAt.eq = null` | trashed assets are returned |
| At least one person (OR) | `personIds.any` | – (`all` = AND, `none` = exclude) |
| Partner photos | not filterable here | own **and partner** assets are returned (open decision, PROJECT_PLAN A.1.4) |

### Month and timezone handling

- `takenAt` is compared with `asset.fileCreatedAt` (UTC instant).
- `localDateTime` is the capture wall-clock time from EXIF, stored as if it were UTC.
- Month membership is decided on `localDateTime`. The server-side `takenAt` window is
  widened by 14 hours on each side (the maximum UTC offset) so no candidate is lost,
  and the application then drops items whose `localDateTime` month does not match.
- Assets without a usable `localDateTime` are excluded and counted in the result
  summary ("N photos skipped: missing capture date").
- The configured `IMMICH_MEMORIES_TIMEZONE` only determines the default "current
  month" and the current year.

### Response fields used

From `AssetResponseDto`: `id`, `type`, `visibility`, `isTrashed`, `localDateTime`,
`fileCreatedAt`, `checksum` (base64 SHA-1, used for exact duplicate detection),
`width`, `height`, `originalMimeType`, `people[].id/name` (with `withPeople: true`),
`isEdited`, `duplicateId` (Immich's own duplicate grouping, may be used as a hint),
`stack`.

The client validates responses with Pydantic models that ignore unknown fields
and fail clearly on missing required ones.

### People

`GET /api/people?size=1000&page=N&withHidden=false` → `PeopleResponseDto`
(`people`, `total`, `hidden`, `hasNextPage`). Only named, non-hidden people are
offered by default.

### Thumbnails and downloads

- `GET /api/assets/{id}/thumbnail?size=thumbnail|preview|fullsize` for the gallery
  (proxied through the backend, never fetched by the browser directly).
- `GET /api/assets/{id}/original` for export input. Whether to request the edited
  version (`edited=true`) is an open decision (PROJECT_PLAN A.1.10).
- Asset IDs are validated as UUIDs before they are placed in a path.

## Known pitfalls

- `withStacked: false` removes **all** stacked assets (filters `stackId IS NULL`),
  not just the non-primary ones.
- Legacy fields still accepted in 3.2–3.4 are deprecated and may be removed.
- `GET /api/server/features` is deprecated.

## Re-verification checklist (per supported Immich release)

1. Download `open-api/immich-openapi-specs.json` for the release tag.
2. Diff the operations in the allowlist (path, method, permission, parameters).
3. Diff `MetadataSearchDto`, `SearchFilter`, `AssetResponseDto`, `PeopleResponseDto`.
4. Check `searchAssetBuilder` for changes to default exclusions.
5. Run the contract tests against recorded fixtures for that version.
6. Update the table above and `CHANGELOG.md`.
