"""One switch per journal question: today's answer, mirrored from NOOP and settable from Home Assistant."""

from __future__ import annotations

import hashlib
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import SIGNAL_DATA_UPDATED, STARTER_QUESTIONS
from .entity import NoopEntity
from .journal import norm_question


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    runtime = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new() -> None:
        new = []
        for question in STARTER_QUESTIONS + runtime.view.journal_questions():
            identity = norm_question(question)
            if identity not in known:
                known.add(identity)
                new.append(JournalSwitch(entry, question))
        if new:
            async_add_entities(new)

    add_new()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_DATA_UPDATED, add_new))


class JournalSwitch(NoopEntity, SwitchEntity):
    """On = answered yes today, off = answered no or not answered (see the `answered` attribute).

    Turning it on or off sends a signed entry to NOOP. The new state shows straight away as pending,
    and is confirmed when NOOP pushes its journal back (usually within a minute).
    """

    def __init__(self, entry: ConfigEntry, question: str) -> None:
        digest = hashlib.sha1(norm_question(question).encode("utf-8")).hexdigest()[:12]
        super().__init__(entry, f"journal_{digest}")
        self.question = question
        self._attr_name = question

    @property
    def icon(self) -> str:
        return "mdi:notebook-check" if self.is_on else "mdi:notebook-outline"

    @property
    def is_on(self) -> bool:
        day = self.runtime.today()
        pending = self.runtime.pending_for(day, self.question)
        if pending is not None:
            return pending["op"] == "set" and bool(pending["yes"])
        record = self.runtime.view.journal_record(day, self.question)
        return bool(record and record["data"].get("answeredYes"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        day = self.runtime.today()
        record = self.runtime.view.journal_record(day, self.question)
        data = record["data"] if record else {}
        return {
            "day": day,
            "answered": record is not None,
            "value": data.get("numericValue"),
            "notes": data.get("notes"),
            "pending": self.runtime.pending_for(day, self.question) is not None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.runtime.async_send_journal(op="set", question=self.question, yes=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.runtime.async_send_journal(op="set", question=self.question, yes=False)
