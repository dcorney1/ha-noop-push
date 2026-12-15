"""Daily values land in long-term statistics under their own dates."""

from __future__ import annotations

import datetime as dt
import gzip
from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.noop_push.const import DOMAIN

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """The recorder must be set up before hass, so request it first in this module."""
    yield


async def test_daily_metrics_become_dated_statistics(
    recorder_mock, hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    await hass.config.async_set_time_zone("America/Denver")
    freezer.move_to("2026-12-15T16:00:00+00:00")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={"token": "t", "notify_service": "", "app_package": "x"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()
    for name in ("01_daily_noop", "02_daily_import"):
        body = gzip.compress((FIXTURES / f"{name}.ndjson").read_bytes())
        response = await client.post(
            "/api/noop_push", data=body, headers={"Authorization": "Bearer t", "Content-Encoding": "gzip"}
        )
        assert response.status == 200
    await async_wait_recording_done(hass)

    start = dt_util.as_utc(dt_util.start_of_local_day(dt.date(2026, 12, 1)))
    stats = await recorder_mock.async_add_executor_job(
        statistics_during_period, hass, start, None, {"noop_push:recovery", "noop_push:sleep_efficiency"},
        "hour", None, {"mean"},
    )
    recovery = {dt_util.as_local(dt_util.utc_from_timestamp(r["start"])).date().isoformat(): r["mean"]
                for r in stats["noop_push:recovery"]}
    # On-phone scores win where both sources have a day; the import fills a day the phone lacks.
    assert recovery == {"2026-12-02": 66.0, "2026-12-13": 55.0, "2026-12-14": 71.0, "2026-12-15": 83.0}
    efficiency = [r["mean"] for r in stats["noop_push:sleep_efficiency"]]
    assert efficiency[-1] == 93.0  # stored as a fraction by NOOP, shown as a percent
