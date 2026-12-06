import os

import pytest


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every test independent of the developer's environment."""
    for name in list(os.environ):
        if name.startswith("IMMICH_MEMORIES_"):
            monkeypatch.delenv(name)
