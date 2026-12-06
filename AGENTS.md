# Agent instructions

Shared instructions for all AI coding agents (OpenAI Codex, Claude Code and others)
working in this repository. Human contributors are welcome to follow them too.

The **project owner** makes final architectural, functional and security decisions
and is the only one who approves and merges pull requests.

## Read first

1. [docs/HANDOFF.md](docs/HANDOFF.md) – current status, active branch, next task.
2. [PROJECT_PLAN.md](PROJECT_PLAN.md) – the specification (scope and requirements).
3. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DECISIONS.md](docs/DECISIONS.md).
4. [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) before touching auth, the Immich
   client, image processing, exports or the container.
5. [docs/IMMICH_API.md](docs/IMMICH_API.md) before touching the Immich client.

## Non-negotiable rules

- **Never modify Immich data.** Only operations in the allowlist in
  `docs/IMMICH_API.md` may be called. Adding one needs an ADR and owner approval.
- **Never commit secrets, real photos or personal data** – including in tests,
  fixtures, screenshots, logs and docs. Use synthetic images and fake UUIDs.
- **No telemetry, analytics, CDNs or external services.** All browser assets are
  self-hosted.
- **Never claim tests passed unless you ran them.** Report the exact command and
  result.
- **No destructive Git operations** (force push, `reset --hard` on shared branches,
  rewriting history of others' work).

## Workflow

1. Inspect the repository state first: `git status`, `git log`, open branches, open
   PRs and issues. Do not assume unfinished work by another agent is wrong.
2. Pick or create a GitHub issue. One issue → one branch → one small PR.
3. Branch from up-to-date `main`. Never work directly on `main`.
   Branch names: `<type>/<issue-number>-<short-slug>`, e.g. `feat/4-immich-client`.
   Types: `feat`, `fix`, `docs`, `chore`, `test`, `refactor`, `security`.
4. Keep changes focused. Do not refactor unrelated code. Do not overwrite another
   agent's changes; if you disagree, comment on the PR or issue.
5. Avoid simultaneous changes to shared interfaces (Immich client, database schema,
   service signatures). Announce such changes in `docs/HANDOFF.md` ("Files currently
   being modified") before starting.
6. Run before pushing:
   ```bash
   uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
   ```
7. Open a PR using the template, linking the issue (`Closes #N`). Fill in "Tests
   executed" with real output.
8. Review the other agent's PRs when asked. **Never approve or merge your own PR.**
9. Update `docs/HANDOFF.md` before handing over. Record significant decisions as an
   ADR in `docs/DECISIONS.md` (status *Proposed* until the owner accepts).
10. Leave the repository in a working state: tests green, or failures documented in
    the handoff.

## Commit messages

English, imperative summary line ≤ 72 characters, blank line, details if needed.
Reference the issue (`Refs #N`). Add a `Co-Authored-By` trailer for the agent.

## Code conventions

- Python 3.13, type hints everywhere (`mypy --strict` must pass).
- Ruff for linting and formatting (config in `pyproject.toml`).
- Prefer the standard library; new dependencies need a justification in the PR.
- Immich-specific code lives only in the Immich client module.
- Validate all external input (HTTP requests, Immich responses, image files) at the
  boundary with Pydantic models or explicit checks.
- Secrets are `SecretStr`; never log them, never put them in exceptions.
- No empty placeholder modules or stub implementations.

## Definition of done

See PROJECT_PLAN.md §16. In short: acceptance criteria met, tests added and passing,
lint and types clean, security/privacy impact evaluated, docs and handoff updated,
issue referenced, PR ready for independent review.
