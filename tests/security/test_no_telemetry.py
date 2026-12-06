"""Guard the no-telemetry principle.

FastAPI depends on ``opentelemetry-api``, which is a no-op without an SDK and
exporter. These must never be installed in the application environment.
"""

import importlib.util

import pytest

FORBIDDEN_MODULES = [
    "opentelemetry.sdk",
    "opentelemetry.exporter",
    "sentry_sdk",
]


@pytest.mark.parametrize("module", FORBIDDEN_MODULES)
def test_telemetry_backends_not_installed(module: str) -> None:
    try:
        spec = importlib.util.find_spec(module)
    except ModuleNotFoundError:
        spec = None
    assert spec is None, f"{module} must not be installed (no-telemetry principle)"
