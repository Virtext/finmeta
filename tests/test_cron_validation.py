"""Audit 2026-12-05 #3: config must reject every cron the scheduler can't parse."""
import pytest
from pydantic import ValidationError

from finmeta.config.models import PosterRotation, Schedule


@pytest.mark.parametrize("cron", ["@daily", "0 3 * * * 0", "*/5 * * * * *", "not cron"])
def test_scheduler_unparsable_cron_is_rejected(cron):
    with pytest.raises(ValidationError):
        Schedule(cron=cron)
    with pytest.raises(ValidationError):
        PosterRotation(cron=cron)


@pytest.mark.parametrize("cron", ["0 4 * * 0", "*/15 * * * *", "0 3 1-7 * mon"])
def test_valid_cron_is_accepted(cron):
    assert Schedule(cron=cron).cron == cron
    assert PosterRotation(cron=cron).cron == cron
