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
mkdir -p data
IMMICH_MEMORIES_DATA_DIR="$PWD/data" uv run uvicorn --factory app.main:create_app --reload --port 8080
```

Run the first four before every push; CI runs the same commands.

## Dependencies

- Add runtime dependencies with `uv add <pkg>`, dev tools with `uv add --dev <pkg>`.
- Commit both `pyproject.toml` and `uv.lock`.
- New dependencies need a short justification in the PR (what it does, why the
  standard library is not enough, maintenance status).

## SQLite migrations

Change `app/database/schema.py`, then generate a revision against a disposable
database at the current migration head. Run from the repository root.

```bash
uv run python - <<'PYTHON'
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic import command
from app.database import create_database_engine, initialize_database, migration_config

with TemporaryDirectory() as directory:
    data_dir = Path(directory)
    initialize_database(data_dir)
    engine = create_database_engine(data_dir)
    try:
        with engine.connect() as connection:
            command.revision(migration_config(connection), message="describe change", autogenerate=True)
    finally:
        engine.dispose()
PYTHON
```

Review the generated file under `app/database/migrations/versions/`. Keep
historical migrations self-contained. When using the application timestamp or
UUID types, specify their SQLite storage types (`sa.DateTime()` and
`sa.String(36)`) in the revision. SQLite batch rendering is enabled, but verify
table rebuilds with foreign keys and representative data. Include explicit
data transformations when needed. Keep downgrades disabled. Add a migration
test and run `uv run pytest tests/integration/test_database.py`, which includes
an Alembic schema comparison.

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
