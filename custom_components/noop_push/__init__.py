"""NOOP Push: receive NOOP's self-hosted push in Home Assistant and send journal entries back."""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import statistics
from .const import (
    ADVERTISED_STREAMS,
    CONF_APP_PACKAGE,
    CONF_NOTIFY_SERVICE,
    CONF_TOKEN,
    DEFAULT_APP_PACKAGE,
    DOMAIN,
    EVENT_DATA_RECEIVED,
    EVENT_JOURNAL_UNCONFIRMED,
    MAX_NOTES_CHARS,
    PENDING_TIMEOUT_MINUTES,
    SIGNAL_DATA_UPDATED,
)
from .journal import (
    build_payload,
    build_water_payload,
    derive_key,
    matches,
    norm_question,
    notify_data,
    sign,
    to_ml,
)
from .model import DataView
from .protocol import Batch
from .receiver import STORE_VERSION, Receiver, new_state
from .view import NoopPushView

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.SWITCH]

SERVICE_LOG_JOURNAL = "log_journal"
SERVICE_CLEAR_JOURNAL = "clear_journal"
SERVICE_LOG_WATER = "log_water"

LOG_JOURNAL_SCHEMA = vol.Schema(
    {
        vol.Required("question"): vol.All(cv.string, vol.Length(min=1, max=300)),
        vol.Optional("answer", default=True): cv.boolean,
        vol.Optional("value"): vol.All(vol.Coerce(float), vol.Range(min=-1e9, max=1e9)),
        vol.Optional("notes"): vol.All(cv.string, vol.Length(max=MAX_NOTES_CHARS)),
        vol.Optional("day"): cv.date,
    }
)
LOG_WATER_SCHEMA = vol.Schema(
    {
        vol.Required("amount"): vol.All(vol.Coerce(float), vol.Range(min=-5000, max=5000)),
        vol.Optional("unit", default="oz"): vol.In(["oz", "ml"]),
        vol.Optional("day"): cv.date,
    }
)
CLEAR_JOURNAL_SCHEMA = vol.Schema(
    {
        vol.Required("question"): vol.All(cv.string, vol.Length(min=1, max=300)),
        vol.Optional("day"): cv.date,
    }
)


class NoopRuntime:
    """Everything one config entry owns."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, store: Store, state: dict[str, Any]) -> None:
        self.hass = hass
        self.entry = entry
        self.store = store
        self.streams = list(ADVERTISED_STREAMS)
        self.view = DataView(state)
        self.receiver = Receiver(state, self._save, self._on_applied)
        self.pending: dict[tuple[str, str], dict[str, Any]] = {}
        self.last_received: dt.datetime | None = None

    @property
    def config(self) -> dict[str, Any]:
        return {**self.entry.data, **self.entry.options}

    @property
    def token(self) -> str:
        return self.entry.data[CONF_TOKEN]

    @property
    def notify_service(self) -> str:
        return (self.config.get(CONF_NOTIFY_SERVICE) or "").strip()

    @property
    def app_package(self) -> str:
        return (self.config.get(CONF_APP_PACKAGE) or DEFAULT_APP_PACKAGE).strip()

    async def _save(self) -> None:
        await self.store.async_save(self.receiver.state)

    @callback
    def _on_applied(self, batch: Batch) -> None:
        self.last_received = dt_util.utcnow()
        if batch.stream == "dailyMetric" and batch.window is not None:
            days = {r["key"]["day"] for r in batch.records}
            days |= _days_between(batch.window["startInclusive"], batch.window["endExclusive"])
            statistics.import_daily(self.hass, self.view, days)
        if batch.stream == "journal":
            self._settle_pending()
        self.hass.bus.async_fire(EVENT_DATA_RECEIVED, {"stream": batch.stream, "device_id": batch.device_id})
        async_dispatcher_send(self.hass, SIGNAL_DATA_UPDATED)

    # ------------------------------------------------------------------------------ journal

    def today(self) -> str:
        return dt_util.now().date().isoformat()

    async def async_send_journal(
        self,
        *,
        op: str,
        question: str,
        day: str | None = None,
        yes: bool = True,
        value: float | None = None,
        notes: str | None = None,
        include_notes: bool = False,
    ) -> None:
        """Sign and send one entry through the companion app; track it until NOOP pushes it back."""
        question = " ".join(question.split())
        day = day or self.today()
        if value is not None:
            yes = True
        payload = build_payload(
            op=op, day=day, question=question, ts_ms=int(dt_util.utcnow().timestamp() * 1000),
            yes=yes, value=value, notes=notes, include_notes=include_notes,
        )
        await self._broadcast(payload)
        self.pending[(day, norm_question(question))] = {
            "op": op, "yes": yes, "value": value, "question": question, "day": day,
            "sent_at": dt_util.utcnow(),
        }
        async_dispatcher_send(self.hass, SIGNAL_DATA_UPDATED)

    async def async_send_water(self, *, amount: float, unit: str = "oz", day: str | None = None) -> int:
        """Add (or, negative, remove) water on NOOP's Hydration tracker. Returns the millilitres sent.

        NOOP does not push hydration back, so there is nothing to confirm against; each entry has its
        own id and NOOP applies it at most once.
        """
        ml = to_ml(amount, unit)
        if ml == 0 or abs(ml) > 5000:
            raise ServiceValidationError("The amount must be between 1 ml and 5000 ml, either way")
        payload = build_water_payload(
            day=day or self.today(), ml=ml, entry_id=str(uuid.uuid4()),
            ts_ms=int(dt_util.utcnow().timestamp() * 1000),
        )
        await self._broadcast(payload)
        return ml

    async def _broadcast(self, payload: str) -> None:
        """Sign a payload and hand it to the companion app on the phone."""
        service = self.notify_service.removeprefix("notify.")
        if not service:
            raise ServiceValidationError(
                "Set the phone's notify service in the NOOP Push options before sending entries to NOOP"
            )
        if not self.hass.services.has_service("notify", service):
            raise ServiceValidationError(f"Notify service notify.{service} not found")
        signature = sign(derive_key(self.token), payload)
        try:
            await self.hass.services.async_call(
                "notify",
                service,
                {"message": "command_broadcast_intent", "data": notify_data(self.app_package, payload, signature)},
                blocking=True,
            )
        except HomeAssistantError:
            raise
        except Exception as err:  # noqa: BLE001 - surface any notify failure to the caller
            raise HomeAssistantError(f"Could not send the entry to NOOP: {err}") from err

    def pending_for(self, day: str, question: str) -> dict[str, Any] | None:
        return self.pending.get((day, norm_question(question)))

    @callback
    def _settle_pending(self) -> None:
        for key, desired in list(self.pending.items()):
            if matches(self.view.journal_record(desired["day"], desired["question"]), desired):
                del self.pending[key]

    @callback
    def expire_pending(self, now: dt.datetime | None = None) -> None:
        cutoff = dt_util.utcnow() - dt.timedelta(minutes=PENDING_TIMEOUT_MINUTES)
        expired = [k for k, v in self.pending.items() if v["sent_at"] < cutoff]
        for key in expired:
            desired = self.pending.pop(key)
            _LOGGER.warning(
                "NOOP has not confirmed the journal entry for %s on %s after %s minutes. Check that the "
                "phone is online, NOOP's self-hosted push is enabled, and the question exists in NOOP",
                desired["question"], desired["day"], PENDING_TIMEOUT_MINUTES,
            )
            self.hass.bus.async_fire(
                EVENT_JOURNAL_UNCONFIRMED,
                {"question": desired["question"], "day": desired["day"], "op": desired["op"]},
            )
        if expired:
            async_dispatcher_send(self.hass, SIGNAL_DATA_UPDATED)


def _days_between(start: str, end_exclusive: str) -> set[str]:
    first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end_exclusive)
    return {(first + dt.timedelta(days=n)).isoformat() for n in range((last - first).days)}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up NOOP Push from a config entry."""
    store: Store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
    state = await store.async_load() or new_state()
    for name, empty in new_state().items():
        state.setdefault(name, empty)
    runtime = NoopRuntime(hass, entry, store, state)

    domain_data = hass.data.setdefault(DOMAIN, {})
    if not domain_data.get("view_registered"):
        hass.http.register_view(NoopPushView())
        domain_data["view_registered"] = True
    domain_data["runtime"] = runtime
    entry.runtime_data = runtime

    _register_services(hass)
    entry.async_on_unload(async_track_time_interval(hass, runtime.expire_pending, dt.timedelta(minutes=1)))
    @callback
    def _new_day(now: dt.datetime) -> None:
        # The journal switches show "today", so they need a refresh when the date rolls over.
        async_dispatcher_send(hass, SIGNAL_DATA_UPDATED)

    entry.async_on_unload(async_track_time_change(hass, _new_day, hour=0, minute=0, second=5))
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry. The HTTP view stays registered and answers 404 until set up again."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data.get(DOMAIN, {}).pop("runtime", None)
        for service in (SERVICE_LOG_JOURNAL, SERVICE_CLEAR_JOURNAL, SERVICE_LOG_WATER):
            hass.services.async_remove(DOMAIN, service)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete stored receiver state when the integration is removed."""
    await Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()


def _runtime(hass: HomeAssistant) -> NoopRuntime:
    runtime = hass.data.get(DOMAIN, {}).get("runtime")
    if runtime is None:
        raise ServiceValidationError("NOOP Push is not set up")
    return runtime


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_LOG_JOURNAL):
        return

    async def log_journal(call: ServiceCall) -> None:
        day = call.data.get("day")
        await _runtime(hass).async_send_journal(
            op="set",
            question=call.data["question"],
            day=day.isoformat() if day else None,
            yes=call.data["answer"],
            value=call.data.get("value"),
            notes=call.data.get("notes"),
            include_notes="notes" in call.data,
        )

    async def clear_journal(call: ServiceCall) -> None:
        day = call.data.get("day")
        await _runtime(hass).async_send_journal(
            op="delete", question=call.data["question"], day=day.isoformat() if day else None
        )

    hass.services.async_register(DOMAIN, SERVICE_LOG_JOURNAL, log_journal, schema=LOG_JOURNAL_SCHEMA)
    async def log_water(call: ServiceCall) -> None:
        day = call.data.get("day")
        await _runtime(hass).async_send_water(
            amount=call.data["amount"], unit=call.data["unit"], day=day.isoformat() if day else None
        )

    hass.services.async_register(DOMAIN, SERVICE_CLEAR_JOURNAL, clear_journal, schema=CLEAR_JOURNAL_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_LOG_WATER, log_water, schema=LOG_WATER_SCHEMA)
