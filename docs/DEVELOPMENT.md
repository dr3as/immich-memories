# Development

## Requirements

- Python 3.13
- [uv](https://docs.astral.sh/uv/) 0.13 or newer
- Docker with Compose (optional locally; CI builds the image)

## Setup

```bash
git clone https://github.com/dr3as/immich-memories.git
cd immich-memories
uv sync            # creates .venv from uv.lock, including dev tools
```

## Everyday commands

```bash
uv run ruff check .            # lint (includes security rules)
uv run ruff format .           # format
uv run mypy                    # strict type checking
uv run pytest                  # tests
uv run bandit -r app           # static security analysis
uv run pip-audit --strict      # known-vulnerability check of dependencies
uv run uvicorn --factory app.main:create_app --reload --port 8080
```

Run the first four before every push; CI runs the same commands.

## Dependencies

- Add runtime dependencies with `uv add <pkg>`, dev tools with `uv add --dev <pkg>`.
- Commit both `pyproject.toml` and `uv.lock`.
- New dependencies need a short justification in the PR (what it does, why the
  standard library is not enough, maintenance status).

## Tests

- `tests/unit/` – pure logic, no network, no filesystem outside `tmp_path`.
- `tests/integration/` – Immich client against mocked HTTP responses (recorded
  fixtures, no real server), SQLite, exports.
- `tests/security/` – regression tests for the threat model.
- `tests/e2e/` – Playwright, added with the UI.
- Test images must be synthetic (generated in the test) or openly licensed with the
  license noted next to the file. Never real family photos.

Tests must not need a real Immich server. Live compatibility testing against a
throw-away Immich instance is opt-in via environment variables (to be defined in the
client issue).

## Branches and commits

See [AGENTS.md](../AGENTS.md): feature branches only, small PRs linked to an issue,
no direct commits to `main`.

## Container

```bash
mkdir -p secrets && printf '%s' 'your-immich-api-key' > secrets/immich_api_key
sudo chown 10001:10001 secrets/immich_api_key && sudo chmod 0400 secrets/immich_api_key
cp .env.example .env   # set IMMICH_MEMORIES_IMMICH_URL
docker compose up --build
```

The UI is then on <http://127.0.0.1:8080> (only `/healthz` exists in v0.1.0-dev).
