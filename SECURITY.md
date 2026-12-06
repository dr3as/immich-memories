# Security policy

Immich Memories handles private family photos. Security reports are very welcome.

## Supported versions

Until v1.0.0, only the latest release (and `main`) receives security fixes.

## Reporting a vulnerability

**Do not open a public issue.** Report privately via
[GitHub private vulnerability reporting](https://github.com/dr3as/immich-memories/security/advisories/new).

Please include affected version, impact, and steps to reproduce. Do not include real
photos or personal data; use synthetic test data.

What to expect:

- Acknowledgement within 7 days.
- An initial assessment within 14 days.
- Coordinated disclosure: a fix and advisory are published together; reporters are
  credited unless they prefer otherwise.

This is a volunteer project maintained in spare time; timelines are best effort.

## Scope

In scope: this repository's code, container image and example deployment.

Out of scope: vulnerabilities in Immich itself (report them to the
[Immich project](https://github.com/immich-app/immich/security)), and issues that
require an already-compromised host or admin account.

## Handling of automated findings

CI runs Gitleaks, pip-audit, Bandit and Trivy. Findings are triaged as follows:

| Severity | Target |
|---|---|
| Critical / High, exploitable in our usage | Fix before the next merge to `main` |
| Critical / High, not reachable | Fix or upgrade within 14 days; document reasoning in the PR |
| Medium / Low | Handled through regular Dependabot updates |

A finding may only be suppressed with an inline comment or ignore-file entry that
states the reason, the reviewer and a review date. Suppressions are reviewed at each
milestone.

## Design

See [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) for the threat model and controls.
