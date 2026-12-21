"""Read-side view of the receiver state: merges NOOP's per-source rows into current values.

NOOP sends each data source separately. Scores it computed on the phone arrive under a device id
ending in "-noop"; imports arrive under their own ids. This module picks, per field and per day,
the first non-empty value in a fixed priority order, preferring the most recently active install.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .const import JOURNAL_IMPORTED_SOURCE, JOURNAL_NATIVE_SOURCE
from .journal import norm_question

IMPORT_SOURCES = {"apple-health", "health-connect"}


@dataclass(frozen=True)
class MetricSpec:
    """A dailyMetric column exposed in Home Assistant."""

    field: str
    key: str
    name: str
    unit: str | None
    icon: str | None = None
    device_class: str | None = None
    precision: int | None = None


DAILY_METRICS: list[MetricSpec] = [
    MetricSpec("recovery", "recovery", "Recovery", "%", "mdi:battery-heart-variant", precision=0),
    MetricSpec("strain", "strain", "Strain", None, "mdi:lightning-bolt", precision=1),
    MetricSpec("avgHrv", "hrv", "HRV", "ms", "mdi:heart-pulse", precision=0),
    MetricSpec("restingHr", "resting_heart_rate", "Resting heart rate", "bpm", "mdi:heart", precision=0),
    MetricSpec("totalSleepMin", "sleep_total", "Sleep", "min", "mdi:sleep", "duration", 0),
    MetricSpec("deepMin", "sleep_deep", "Deep sleep", "min", "mdi:sleep", "duration", 0),
    MetricSpec("remMin", "sleep_rem", "REM sleep", "min", "mdi:sleep", "duration", 0),
    MetricSpec("lightMin", "sleep_light", "Light sleep", "min", "mdi:sleep", "duration", 0),
    MetricSpec("efficiency", "sleep_efficiency", "Sleep efficiency", "%", "mdi:percent", precision=0),
    MetricSpec("disturbances", "sleep_disturbances", "Sleep disturbances", None, "mdi:alert-circle-outline", precision=0),
    MetricSpec("spo2Pct", "spo2", "Blood oxygen", "%", "mdi:water-percent", precision=1),
    MetricSpec("skinTempDevC", "skin_temperature_deviation", "Skin temperature deviation", "°C", "mdi:thermometer", precision=2),
    MetricSpec("respRateBpm", "respiratory_rate", "Respiratory rate", "breaths/min", "mdi:lungs", precision=1),
    MetricSpec("steps", "steps", "Steps", "steps", "mdi:walk", precision=0),
    MetricSpec("activeKcalEst", "active_calories", "Active calories", "kcal", "mdi:fire", precision=0),
    MetricSpec("exerciseCount", "exercise_count", "Workouts", None, "mdi:dumbbell", precision=0),
]


def device_rank(device_id: str) -> int:
    """Lower is preferred."""
    if device_id.endswith("-noop"):
        return 0
    if device_id in IMPORT_SOURCES:
        return 2
    return 1


def normalize(field: str, value: Any) -> Any:
    """Match NOOP's own display: efficiency may be stored as a fraction or as a percent."""
    if field == "efficiency" and isinstance(value, (int, float)) and value <= 1.0:
        return value * 100.0
    return value


class DataView:
    """Merged, read-only access to receiver state."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    def _scopes(self, stream: str) -> list[tuple[str, str, dict[str, Any]]]:
        """(sourceId, deviceId, rows) ordered by preference."""
        sources = self.state.get("sources", {})
        out = []
        for scope, rows in self.state.get("rows", {}).get(stream, {}).items():
            source_id, device_id = scope.split("|", 1)
            out.append((source_id, device_id, rows))
        out.sort(key=lambda s: (device_rank(s[1]), -sources.get(s[0], 0), s[1]))
        return out

    def daily(self) -> dict[str, dict[str, tuple[Any, str]]]:
        """day -> field -> (value, deviceId), first non-null value by preference."""
        merged: dict[str, dict[str, tuple[Any, str]]] = {}
        for _source, device_id, rows in self._scopes("dailyMetric"):
            for record in rows.values():
                day = record["key"]["day"]
                fields = merged.setdefault(day, {})
                for name, value in record["data"].items():
                    if value is not None and name not in fields:
                        fields[name] = (normalize(name, value), device_id)
        return merged

    def latest_metric(self, field: str, today: str) -> tuple[Any, str, str] | None:
        """(value, day, deviceId) from the most recent day up to today that has the field."""
        daily = self.daily()
        for day in sorted(daily, reverse=True):
            if day <= today and field in daily[day]:
                value, device_id = daily[day][field]
                return value, day, device_id
        return None

    def latest_record(self, stream: str, sort_field: str = "startTs") -> tuple[dict[str, Any], str] | None:
        """Newest record of a replace-window stream across preferred scopes."""
        best: tuple[dict[str, Any], str] | None = None
        for _source, device_id, rows in self._scopes(stream):
            for record in rows.values():
                if best is None or record["key"][sort_field] > best[0]["key"][sort_field]:
                    best = (record, device_id)
        return best

    def workouts_between(self, start_ts: float, end_ts: float) -> list[dict[str, Any]]:
        """Workouts starting in [start_ts, end_ts), one per workout across preferred scopes.

        The same workout can arrive from the strap and from an import; a record starting within five
        minutes of one already taken, with the same sport, is treated as the same workout.
        """
        taken: list[dict[str, Any]] = []
        for _source, _device_id, rows in self._scopes("workout"):
            for record in sorted(rows.values(), key=lambda r: r["key"]["startTs"]):
                start = record["key"]["startTs"]
                if not start_ts <= start < end_ts:
                    continue
                if any(t["key"]["sport"] == record["key"]["sport"] and abs(t["key"]["startTs"] - start) < 300 for t in taken):
                    continue
                taken.append(record)
        return sorted(taken, key=lambda r: r["key"]["startTs"])

    def battery(self) -> dict[str, Any] | None:
        """Newest battery sample from any strap."""
        latest = self.state.get("latest", {}).get("battery", {})
        records = [r for r in latest.values() if r is not None]
        return max(records, key=lambda r: r["key"]["ts"]) if records else None

    def journal_record(self, day: str, question: str) -> dict[str, Any] | None:
        """The native (in-app or Home Assistant) answer for a day, matched on NOOP's question identity."""
        wanted = norm_question(question)
        for _source, device_id, rows in self._scopes("journal"):
            if device_id != JOURNAL_NATIVE_SOURCE:
                continue
            for record in rows.values():
                if record["key"]["day"] == day and norm_question(record["key"]["question"]) == wanted:
                    return record
        return None

    def journal_questions(self) -> list[str]:
        """Questions seen in native or imported journal rows, verbatim."""
        seen: dict[str, str] = {}
        for _source, device_id, rows in self._scopes("journal"):
            if device_id not in (JOURNAL_NATIVE_SOURCE, JOURNAL_IMPORTED_SOURCE):
                continue
            for record in rows.values():
                question = record["key"]["question"]
                seen.setdefault(norm_question(question), question.strip())
        return list(seen.values())
