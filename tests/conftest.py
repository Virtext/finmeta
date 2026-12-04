import pytest


@pytest.fixture(autouse=True)
def _reset_alert_sink():
    """A test's alert sink must never leak into later tests."""
    yield
    from finmeta.engine import alerts
    alerts.set_sink(None)
