"""Receiver semantics: idempotency, replacement windows, multipart staging, reappearing windows."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

from custom_components.noop_push.const import ADVERTISED_STREAMS
from custom_components.noop_push.protocol import ProtocolError, parse_batch
from custom_components.noop_push.receiver import Receiver, new_state

FIXTURES = Path(__file__).parent / "fixtures"
STREAMS = set(ADVERTISED_STREAMS)
NOW = 1797350400.0  # 2026-12-15 09:00 -07:00


def batch(name: str):
    return parse_batch((FIXTURES / f"{name}.ndjson").read_bytes(), STREAMS)


def journal_batch(records: list[tuple[str, str, bool]], *, rid: str, batch_id: str, part=1, parts=1, device="noop-journal"):
    header = {
        "batchId": batch_id, "delivery": "replace_window", "deviceId": device, "endCursor": None,
        "protocolVersion": "1.0", "recordCount": len(records), "sourceId": "3a3486dd-5030-4e17-a00d-a781399890f9",
        "startCursor": None, "stream": "journal", "type": "batch",
        "window": {"endExclusive": "2026-12-16", "part": part, "parts": parts, "replacementId": rid,
                   "selector": "day", "startInclusive": "2026-12-15"},
    }
    lines = [header] + [
        {"data": {"answeredYes": yes, "notes": None, "numericValue": None}, "key": {"day": day, "question": q}, "type": "record"}
        for day, q, yes in records
    ]
    body = "".join(json.dumps(x, separators=(",", ":"), sort_keys=True) + "\n" for x in lines)
    return parse_batch(body.encode(), STREAMS)


class Saver:
    def __init__(self) -> None:
        self.saves = 0

    async def __call__(self) -> None:
        self.saves += 1


def make() -> tuple[Receiver, Saver, list]:
    saver = Saver()
    applied: list = []
    receiver = Receiver(new_state(), saver, applied.append, clock=lambda: NOW)
    return receiver, saver, applied


def rows(receiver: Receiver, stream: str, device: str) -> dict:
    return receiver.state["rows"][stream][f"3a3486dd-5030-4e17-a00d-a781399890f9|{device}"]


async def test_ack_is_returned_after_save_and_cached() -> None:
    receiver, saver, applied = make()
    b = batch("03_journal")
    ack = await receiver.handle(b)
    assert ack == b.ack()
    assert saver.saves == 1 and len(applied) == 1
    # A retry returns the same ack without re-applying or saving.
    assert await receiver.handle(batch("03_journal")) == ack
    assert saver.saves == 1 and len(applied) == 1


async def test_same_batch_id_with_different_bytes_conflicts() -> None:
    receiver, _, _ = make()
    b = batch("03_journal")
    await receiver.handle(b)
    b.body_sha256 = "0" * 64
    with pytest.raises(ProtocolError) as err:
        await receiver.handle(b)
    assert err.value.status == 409


async def test_replace_window_deletes_absent_rows_and_keeps_outside_rows() -> None:
    receiver, _, _ = make()
    await receiver.handle(batch("03_journal"))
    assert len(rows(receiver, "journal", "noop-journal")) == 3
    await receiver.handle(batch("08_journal_after_clear"))
    stored = rows(receiver, "journal", "noop-journal")
    questions = sorted(r["key"]["question"] for r in stored.values())
    assert questions == ["Caffeine (mg)", "Did you drink any alcohol?"]
    caffeine = next(r for r in stored.values() if r["key"]["question"] == "Caffeine (mg)")
    assert caffeine["data"]["numericValue"] == 200.0


async def test_empty_window_deletes_everything_in_it() -> None:
    receiver, _, _ = make()
    await receiver.handle(batch("05_workout"))
    assert len(rows(receiver, "workout", "my-whoop-noop")) == 1
    await receiver.handle(batch("10_workout_empty"))
    assert rows(receiver, "workout", "my-whoop-noop") == {}


async def test_multipart_applies_only_when_complete() -> None:
    receiver, saver, applied = make()
    await receiver.handle(batch("09_multi_part1"))
    assert "journal" not in receiver.state["rows"] or not receiver.state["rows"]["journal"]
    assert saver.saves == 1 and applied == []
    await receiver.handle(batch("09_multi_part2"))
    assert len(rows(receiver, "journal", "multi-test")) == 14 * 400
    assert len(applied) == 1
    assert receiver.state["staging"] == {}


async def test_newer_generation_supersedes_and_late_parts_are_refused() -> None:
    receiver, _, _ = make()
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    await receiver.handle(journal_batch([("2026-12-15", "A", True)], rid=old, batch_id=str(uuid.uuid4()), part=1, parts=2))
    await receiver.handle(journal_batch([("2026-12-15", "B", True)], rid=new, batch_id=str(uuid.uuid4())))
    with pytest.raises(ProtocolError) as err:
        await receiver.handle(journal_batch([("2026-12-15", "C", True)], rid=old, batch_id=str(uuid.uuid4()), part=2, parts=2))
    assert err.value.status == 409
    assert [r["key"]["question"] for r in rows(receiver, "journal", "noop-journal").values()] == ["B"]


async def test_window_that_returns_to_an_earlier_state_is_applied_again() -> None:
    """NOOP's ids are content-derived: yes -> no -> yes on one day re-sends the first batch byte for byte."""
    receiver, saver, applied = make()
    yes = journal_batch([("2026-12-15", "Did you use a sauna?", True)], rid="11111111-1111-5111-8111-111111111111",
                        batch_id="aaaaaaaa-aaaa-5aaa-8aaa-aaaaaaaaaaaa")
    no = journal_batch([("2026-12-15", "Did you use a sauna?", False)], rid="22222222-2222-5222-8222-222222222222",
                       batch_id="bbbbbbbb-bbbb-5bbb-8bbb-bbbbbbbbbbbb")
    await receiver.handle(yes)
    await receiver.handle(no)
    ack = await receiver.handle(yes)  # identical bytes, identical ids
    assert ack == yes.ack()
    (record,) = rows(receiver, "journal", "noop-journal").values()
    assert record["data"]["answeredYes"] is True
    assert len(applied) == 3
    # ...while a genuine retry of the current state is still a no-op.
    await receiver.handle(yes)
    assert len(applied) == 3


async def test_append_keeps_newest_sample() -> None:
    receiver, _, _ = make()
    await receiver.handle(batch("06_battery_a"))
    await receiver.handle(batch("07_battery_b"))
    latest = receiver.state["latest"]["battery"]["3a3486dd-5030-4e17-a00d-a781399890f9|my-whoop"]
    assert latest["data"]["charging"] is True and latest["data"]["soc"] == 77.0


async def test_heavy_columns_are_not_stored() -> None:
    receiver, _, _ = make()
    await receiver.handle(batch("04_sleep"))
    (record,) = rows(receiver, "sleepSession", "my-whoop-noop").values()
    assert "motionJSON" not in record["data"] and "stagesJSON" not in record["data"]
    assert record["data"]["endTs"] == 1797340500
