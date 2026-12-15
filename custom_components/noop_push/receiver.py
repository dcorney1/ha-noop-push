"""Receiver state for NOOP push protocol 1.0: idempotency, replace-window staging, storage.

Pure Python. Persistence is a callback so tests and Home Assistant can supply their own; an
acknowledgement is returned only after that callback has completed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import time
from typing import Any
import uuid

from .const import ACK_RETAIN_DAYS, RETAIN_DAYS
from .protocol import APPEND, Batch, ProtocolError, in_window, key_string, selector_value

# Large text columns that nothing in Home Assistant reads; dropped before storage to keep the
# store small. Everything else NOOP sends is kept verbatim, including unknown future members.
DROPPED_COLUMNS = {
    "sleepSession": {"stagesJSON", "motionJSON", "sleepStateJSON"},
    "workout": {"routePolyline"},
}

MAX_SUPERSEDED_IDS = 50
STORE_VERSION = 1


def new_state() -> dict[str, Any]:
    """Empty receiver state with a fresh receiverStateId."""
    return {
        "version": STORE_VERSION,
        "receiverStateId": str(uuid.uuid4()),
        "acks": {},          # "source|device|batchId" -> {"sha", "ack", "at"}
        "staging": {},       # "source|device|stream" -> incomplete replacement generation
        "superseded": {},    # "source|device|stream" -> [replacementId, ...]
        "applied": {},       # "source|device|stream" -> replacementId most recently applied
        "rows": {},          # stream -> "source|device" -> keyString -> record
        "latest": {},        # append stream -> "source|device" -> newest record by ts
        "sources": {},       # sourceId -> last seen (unix seconds)
    }


class Receiver:
    """Applies validated batches to a JSON-serialisable state dict."""

    def __init__(
        self,
        state: dict[str, Any],
        save: Callable[[], Awaitable[None]],
        on_applied: Callable[[Batch], None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.state = state
        self._save = save
        self._on_applied = on_applied
        self._clock = clock
        self._lock = asyncio.Lock()

    @property
    def receiver_state_id(self) -> str:
        return self.state["receiverStateId"]

    async def handle(self, batch: Batch) -> dict[str, Any]:
        """Apply one batch and return its acknowledgement, or raise ProtocolError."""
        async with self._lock:
            ack_key = f"{batch.source_id}|{batch.device_id}|{batch.batch_id}"
            previous = self.state["acks"].get(ack_key)
            reapply = False
            if previous is not None:
                if previous["sha"] != batch.body_sha256:
                    raise ProtocolError(409, "batch_id_conflict")
                if batch.delivery == APPEND or not self._is_reappearance(batch):
                    return previous["ack"]
                # NOOP derives batch and replacement ids from content, so a window that returns to an
                # earlier state (an answer flipped yes -> no -> yes on one day) arrives byte-identical
                # to a batch already acknowledged. It is not a retry: a newer generation was applied
                # since, so the old state must be applied again or the receiver would keep the newer one.
                reapply = True

            applied = False
            if batch.delivery == APPEND:
                self._apply_append(batch)
                applied = True
            else:
                applied = self._stage_replacement(batch, reapply=reapply)

            now = self._clock()
            self.state["sources"][batch.source_id] = now
            ack = batch.ack()
            self.state["acks"][ack_key] = {"sha": batch.body_sha256, "ack": ack, "at": now}
            self._prune(now)
            await self._save()
        if applied and self._on_applied is not None:
            self._on_applied(batch)
        return ack

    # ----------------------------------------------------------------------------------- append

    def _apply_append(self, batch: Batch) -> None:
        # Only the newest sample per scope is kept: Home Assistant shows current values, and the
        # append streams this receiver advertises (battery) are not useful as a long history here.
        scope = f"{batch.source_id}|{batch.device_id}"
        latest = self.state["latest"].setdefault(batch.stream, {})
        current = latest.get(scope)
        for record in batch.records:
            if current is None or record["key"]["ts"] >= current["key"]["ts"]:
                current = record
        latest[scope] = current

    # ------------------------------------------------------------------------- replace window

    def _is_reappearance(self, batch: Batch) -> bool:
        """True when an already-acknowledged replacement part is not a plain retry."""
        scope = f"{batch.source_id}|{batch.device_id}|{batch.stream}"
        rid = batch.replacement_id
        staging = self.state["staging"].get(scope)
        if staging is not None and staging["replacementId"] == rid:
            return False  # retry of a part of the generation still being collected
        return self.state["applied"].get(scope) != rid

    def _stage_replacement(self, batch: Batch, *, reapply: bool = False) -> bool:
        """Stage one part; apply atomically when the set is complete. True when applied."""
        scope = f"{batch.source_id}|{batch.device_id}|{batch.stream}"
        window = batch.window
        assert window is not None
        rid = window["replacementId"]
        superseded = self.state["superseded"].setdefault(scope, [])
        if rid in superseded:
            if not reapply:
                raise ProtocolError(409, "superseded_generation")
            superseded.remove(rid)

        bounds = {k: window[k] for k in ("selector", "startInclusive", "endExclusive", "parts")}
        staging = self.state["staging"].get(scope)
        if staging is not None and staging["replacementId"] != rid:
            # The first part of a newer generation supersedes every older incomplete one.
            superseded.append(staging["replacementId"])
            del superseded[:-MAX_SUPERSEDED_IDS]
            staging = None
        if staging is None:
            staging = {"replacementId": rid, "bounds": bounds, "parts": {}}
            self.state["staging"][scope] = staging
        elif staging["bounds"] != bounds:
            raise ProtocolError(409, "replacement_conflict")

        part_key = str(window["part"])
        existing = staging["parts"].get(part_key)
        if existing is not None and existing["batchId"] != batch.batch_id:
            raise ProtocolError(409, "part_conflict")
        staging["parts"][part_key] = {"batchId": batch.batch_id, "records": batch.records}
        if len(staging["parts"]) < window["parts"]:
            return False

        records = [r for n in range(1, window["parts"] + 1) for r in staging["parts"][str(n)]["records"]]
        identities = [key_string(batch.stream, r["key"]) for r in records]
        if len(set(identities)) != len(identities):
            del self.state["staging"][scope]
            raise ProtocolError(400, "duplicate_key")
        self._apply_window(batch, window, records)
        del self.state["staging"][scope]
        self.state["applied"][scope] = rid
        # A completed generation can no longer take new parts; a retried part hits the ack cache.
        superseded.append(rid)
        del superseded[:-MAX_SUPERSEDED_IDS]
        return True

    def _apply_window(self, batch: Batch, window: dict[str, Any], records: list[dict[str, Any]]) -> None:
        rows = self.state["rows"].setdefault(batch.stream, {}).setdefault(
            f"{batch.source_id}|{batch.device_id}", {}
        )
        incoming = {key_string(batch.stream, r["key"]): r for r in records}
        for identity in [k for k, r in rows.items() if in_window(selector_value(batch.stream, r), window)]:
            if identity not in incoming:
                del rows[identity]
        dropped = DROPPED_COLUMNS.get(batch.stream, set())
        for identity, record in incoming.items():
            rows[identity] = {
                "key": record["key"],
                "data": {k: v for k, v in record["data"].items() if k not in dropped},
            }

    # --------------------------------------------------------------------------------- upkeep

    def _prune(self, now: float) -> None:
        ack_horizon = now - ACK_RETAIN_DAYS * 86400
        acks = self.state["acks"]
        for key in [k for k, v in acks.items() if v["at"] < ack_horizon]:
            del acks[key]
        row_horizon_ts = int(now - RETAIN_DAYS * 86400)
        row_horizon_day = time.strftime("%Y-%m-%d", time.gmtime(row_horizon_ts))
        for stream, scopes in self.state["rows"].items():
            for rows in scopes.values():
                for identity in [k for k, r in rows.items() if _older(stream, r, row_horizon_day, row_horizon_ts)]:
                    del rows[identity]


def _older(stream: str, record: dict[str, Any], day: str, ts: int) -> bool:
    value = selector_value(stream, record)
    return value < day if isinstance(value, str) else value < ts
