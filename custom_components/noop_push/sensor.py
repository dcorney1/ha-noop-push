"""Sensors for NOOP's daily metrics, latest sleep and workout, today's workouts, strap battery and diagnostics."""

from __future__ import annotations

import datetime as dt
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import NoopEntity
from .model import DAILY_METRICS, MetricSpec, normalize


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    entities: list[SensorEntity] = [DailyMetricSensor(entry, spec) for spec in DAILY_METRICS]
    entities += [
        SleepTimeSensor(entry, "sleep_start", "Last sleep start"),
        SleepTimeSensor(entry, "sleep_end", "Last sleep end"),
        LastWorkoutSensor(entry),
        WorkoutTodaySensor(entry),
        StrapBatterySensor(entry),
        LastPushSensor(entry),
        JournalPendingSensor(entry),
    ]
    async_add_entities(entities)


def _ts(seconds: Any) -> dt.datetime | None:
    return dt_util.utc_from_timestamp(seconds) if isinstance(seconds, (int, float)) else None


class DailyMetricSensor(NoopEntity, SensorEntity):
    """Most recent value of one daily metric, with the day it belongs to."""

    def __init__(self, entry: ConfigEntry, spec: MetricSpec) -> None:
        super().__init__(entry, spec.key)
        self.spec = spec
        self._attr_name = spec.name
        self._attr_icon = spec.icon
        self._attr_native_unit_of_measurement = spec.unit
        self._attr_suggested_display_precision = spec.precision
        if spec.device_class == "duration":
            self._attr_device_class = SensorDeviceClass.DURATION

    @property
    def native_value(self) -> float | int | None:
        found = self.runtime.view.latest_metric(self.spec.field, self.runtime.today())
        return found[0] if found else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        found = self.runtime.view.latest_metric(self.spec.field, self.runtime.today())
        if not found:
            return {}
        return {"day": found[1], "source": found[2], "statistic_id": f"noop_push:{self.spec.key}"}


class SleepTimeSensor(NoopEntity, SensorEntity):
    """Start or end of the most recent sleep session."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:bed-clock"

    def __init__(self, entry: ConfigEntry, key: str, name: str) -> None:
        super().__init__(entry, key)
        self._end = key == "sleep_end"
        self._attr_name = name

    @property
    def native_value(self) -> dt.datetime | None:
        latest = self.runtime.view.latest_record("sleepSession")
        if not latest:
            return None
        record = latest[0]
        if self._end:
            return _ts(record["data"].get("endTs"))
        return _ts(record["data"].get("startTsAdjusted") or record["key"]["startTs"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        latest = self.runtime.view.latest_record("sleepSession")
        if not latest:
            return {}
        record, source = latest
        data = record["data"]
        start = data.get("startTsAdjusted") or record["key"]["startTs"]
        end = data.get("endTs")
        return {
            "duration_min": round((end - start) / 60) if isinstance(end, (int, float)) else None,
            "efficiency": normalize("efficiency", data.get("efficiency")),
            "resting_heart_rate": data.get("restingHr"),
            "hrv": data.get("avgHrv"),
            "edited_in_noop": data.get("userEdited"),
            "source": source,
        }


class LastWorkoutSensor(NoopEntity, SensorEntity):
    """Start time of the most recent workout, with its details as attributes."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:run"
    _attr_name = "Last workout"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "last_workout")

    @property
    def native_value(self) -> dt.datetime | None:
        latest = self.runtime.view.latest_record("workout")
        return _ts(latest[0]["key"]["startTs"]) if latest else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        latest = self.runtime.view.latest_record("workout")
        if not latest:
            return {}
        record, _source = latest
        data = record["data"]
        duration = data.get("durationS")
        return {
            "sport": record["key"]["sport"],
            "end": _ts(data.get("endTs")),
            "duration_min": round(duration / 60) if isinstance(duration, (int, float)) else None,
            "strain": data.get("strain"),
            "energy_kcal": data.get("energyKcal"),
            "average_heart_rate": data.get("avgHr"),
            "max_heart_rate": data.get("maxHr"),
            "distance_m": data.get("distanceM"),
            "steps": data.get("steps"),
            "recorded_by": data.get("source"),
        }


class WorkoutTodaySensor(NoopEntity, SensorEntity):
    """Minutes of workouts that started today (local time), with totals as attributes."""

    _attr_icon = "mdi:dumbbell"
    _attr_name = "Workout minutes today"
    _attr_native_unit_of_measurement = "min"
    _attr_device_class = SensorDeviceClass.DURATION

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "workout_minutes_today")

    def _today(self) -> list[dict[str, Any]]:
        start = dt_util.start_of_local_day()
        end = start + dt.timedelta(days=1)
        return self.runtime.view.workouts_between(start.timestamp(), end.timestamp())

    @property
    def native_value(self) -> int:
        seconds = sum(r["data"].get("durationS") or 0 for r in self._today())
        return round(seconds / 60)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        workouts = self._today()
        kcal = [r["data"].get("energyKcal") for r in workouts]
        return {
            "workouts": len(workouts),
            "sports": [r["key"]["sport"] for r in workouts],
            "energy_kcal": round(sum(k for k in kcal if isinstance(k, (int, float)))),
        }


class StrapBatterySensor(NoopEntity, SensorEntity):
    """Most recent strap battery reading."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_name = "Strap battery"
    _attr_suggested_display_precision = 0

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "strap_battery")

    @property
    def native_value(self) -> float | None:
        record = self.runtime.view.battery()
        return record["data"].get("soc") if record else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        record = self.runtime.view.battery()
        if not record:
            return {}
        return {
            "charging": record["data"].get("charging"),
            "millivolts": record["data"].get("mv"),
            "measured_at": _ts(record["key"]["ts"]),
        }


class LastPushSensor(NoopEntity, SensorEntity):
    """When NOOP last delivered a batch."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Last push"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "last_push")

    @property
    def native_value(self) -> dt.datetime | None:
        stamps = [a["at"] for a in self.runtime.receiver.state.get("acks", {}).values()]
        return _ts(max(stamps)) if stamps else None


class JournalPendingSensor(NoopEntity, SensorEntity):
    """Journal entries sent from Home Assistant that NOOP has not pushed back yet."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:notebook-clock-outline"
    _attr_name = "Journal entries pending"

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "journal_pending")

    @property
    def native_value(self) -> int:
        return len(self.runtime.pending)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "entries": [
                {"day": p["day"], "question": p["question"], "op": p["op"], "sent_at": p["sent_at"].isoformat()}
                for p in self.runtime.pending.values()
            ]
        }
