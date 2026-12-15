"""Dated daily history as external long-term statistics (statistic ids `noop_push:<metric>`).

Sensor states are stamped when Home Assistant receives them, which can be hours after the day they
describe. These statistics are written with each value's own date instead, so a statistics-graph
card shows the right day even for the 14-day backfill of the first sync.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .model import DAILY_METRICS, DataView

_LOGGER = logging.getLogger(__name__)


def statistic_id(key: str) -> str:
    return f"{DOMAIN}:{key}"


def import_daily(hass: HomeAssistant, view: DataView, days: set[str]) -> None:
    """Write one statistics row per metric per day for the given days."""
    if not days or "recorder" not in hass.config.components:
        return
    try:
        from homeassistant.components.recorder.models import (  # noqa: PLC0415
            StatisticData,
            StatisticMeanType,
            StatisticMetaData,
        )
        from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
            async_add_external_statistics,
        )
    except ImportError:  # pragma: no cover - very old Home Assistant
        _LOGGER.debug("Recorder statistics API unavailable; skipping history import")
        return

    daily = view.daily()
    now = dt_util.utcnow()
    for spec in DAILY_METRICS:
        rows: list[Any] = []
        for day in sorted(days):
            value = daily.get(day, {}).get(spec.field)
            if value is None:
                continue
            start = _day_start(day)
            if start > now:
                continue
            number = float(value[0])
            rows.append(StatisticData(start=start, mean=number, min=number, max=number))
        if not rows:
            continue
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.ARITHMETIC,
            has_sum=False,
            name=f"NOOP {spec.name}",
            source=DOMAIN,
            statistic_id=statistic_id(spec.key),
            unit_class=None,
            unit_of_measurement=spec.unit,
        )
        async_add_external_statistics(hass, metadata, rows)


def _day_start(day: str) -> dt.datetime:
    """Local midnight of the day in UTC, floored to the hour (statistics rows must be hour-aligned)."""
    local = dt_util.start_of_local_day(dt.date.fromisoformat(day))
    return dt_util.as_utc(local).replace(minute=0, second=0, microsecond=0)
