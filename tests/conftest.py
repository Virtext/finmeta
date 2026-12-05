import sys
from pathlib import Path

import pytest

# scripts/ holds dev-only helpers kept out of the shipped package (jf_bootstrap_lib).
sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))

# Shared fixture: test_field_locks, test_notify and test_path_detect use it too.
from tests.test_api import tmp_config  # noqa: F401, E402


@pytest.fixture(autouse=True)
def _reset_alert_sink():
    """A test's alert sink must never leak into later tests."""
    yield
    from finmeta.engine import alerts
    alerts.set_sink(None)
