# Handoff

Update this file before handing work to another agent or the owner.
No secrets or private user information.

## Current status

- **Branch:** `feat/10-result-cap` from `main` at `91db75d`
- **Issue #10:** Discovery now has a configurable result cap, bounded scan
  and page budgets, and a typed stop reason. The result retains the derived
  `truncated` property. Issue #11 can render `discovery_limit_message`.
- **Branch:** `fix/35-people-followups` from `main` at `bcd3929`
- **Issue #35:** One lifespan-owned Immich client per configured process
  serves startup checks and people routes. Discovery and people identity
  verification share a 60-second successful cache for that client and
  database. Concurrent refreshes share one success or failure, and the next
  request after a failure can retry. Request cancellation leaves the shared
  refresh running for other waiters.
- People selection failures render on the page. Invalid submissions keep
  valid checked choices when the directory can be loaded. CSRF and
  same-origin rejections still return 403.
