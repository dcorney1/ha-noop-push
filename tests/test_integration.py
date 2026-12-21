"""End to end through Home Assistant: HTTP endpoint, entities, journal round trip."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import os
from pathlib import Path
from urllib.parse import unquote_plus

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.noop_push.const import DOMAIN
from custom_components.noop_push.journal import derive_key, sign

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "integration-test-token"
SOURCE = "3a3486dd-5030-4e17-a00d-a781399890f9"
ORDER = [
    "01_daily_noop", "02_daily_import", "03_journal", "04_sleep", "05_workout", "06_battery_a",
    "07_battery_b", "08_journal_after_clear", "09_multi_part1", "09_multi_part2", "10_workout_empty",
]


@pytest.fixture
async def setup(hass: HomeAssistant, hass_client_no_auth, freezer):
    await hass.config.async_set_time_zone("America/Denver")
    freezer.move_to("2026-12-15T16:00:00+00:00")
    notify_calls = async_mock_service(hass, "notify", "mobile_app_test_phone")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={"token": TOKEN, "notify_service": "notify.mobile_app_test_phone", "app_package": "com.noop.whoop.staging"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()
    return client, notify_calls, entry


def auth(**extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}", **extra}


async def post(client, body: bytes, gzipped: bool = True):
    headers = auth(**{"Content-Type": "application/x-ndjson; charset=utf-8", "Accept": "application/json"})
    if gzipped:
        headers["Content-Encoding"] = "gzip"
        body = gzip.compress(body)
    return await client.post("/api/noop_push", data=body, headers=headers)


def journal_window(records: list[tuple[str, str, bool, float | None]], rid: str, batch_id: str) -> bytes:
    header = {
        "batchId": batch_id, "delivery": "replace_window", "deviceId": "noop-journal", "endCursor": None,
        "protocolVersion": "1.0", "recordCount": len(records), "sourceId": SOURCE, "startCursor": None,
        "stream": "journal", "type": "batch",
        "window": {"endExclusive": "2026-12-16", "part": 1, "parts": 1, "replacementId": rid,
                   "selector": "day", "startInclusive": "2026-12-15"},
    }
    lines = [header] + [
        {"data": {"answeredYes": yes, "notes": None, "numericValue": value}, "key": {"day": day, "question": q}, "type": "record"}
        for day, q, yes, value in records
    ]
    return "".join(json.dumps(x, separators=(",", ":"), sort_keys=True) + "\n" for x in lines).encode()


def decode_intent(call) -> tuple[str, str]:
    assert call.data["message"] == "command_broadcast_intent"
    data = call.data["data"]
    assert data["intent_package_name"] == "com.noop.whoop.staging"
    assert data["intent_class_name"] == "com.noop.journal.JournalIntentReceiver"
    assert data["intent_action"] == "com.noop.action.JOURNAL_ENTRY"
    extras = {}
    for item in data["intent_extras"].split(","):
        chunks = item.split(":")
        extras[chunks[0]] = unquote_plus(":".join(chunks[1:-1])) if chunks[-1] == "urlencoded" else ":".join(chunks[1:-1])
    return extras["payload"], extras["sig"]


async def test_capabilities_and_auth(hass: HomeAssistant, setup) -> None:
    client, _, _ = setup
    assert (await client.get("/api/noop_push")).status == 401
    bad = await client.get("/api/noop_push", headers={"Authorization": "Bearer wrong"})
    assert bad.status == 401
    assert (await bad.json())["code"] == "unauthorized"
    response = await client.get("/api/noop_push", headers=auth(**{"NOOP-Push-Accept-Version": "1.0"}))
    assert response.status == 200
    body = await response.read()
    caps = json.loads(body)
    assert caps["type"] == "capabilities" and caps["protocolVersion"] == "1.0"
    assert set(caps["streams"]) == {"battery", "dailyMetric", "sleepSession", "workout", "journal"}
    unsupported = await client.get("/api/noop_push", headers=auth(**{"NOOP-Push-Accept-Version": "2.0"}))
    assert unsupported.status == 406
    out = os.environ.get("NOOP_ACK_OUT")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "capabilities.json").write_bytes(body)


async def test_full_push_sequence_and_entities(hass: HomeAssistant, setup) -> None:
    client, _, _ = setup
    events = async_capture_events(hass, "noop_push_data_received")
    out = os.environ.get("NOOP_ACK_OUT")
    for name in ORDER:
        response = await post(client, (FIXTURES / f"{name}.ndjson").read_bytes())
        body = await response.read()
        assert response.status == 200, (name, body)
        assert json.loads(body) == json.loads((FIXTURES / f"{name}.expected_ack.json").read_text()), name
        if out:
            (Path(out) / f"{name}.ack.json").write_bytes(body)
    await hass.async_block_till_done()
    # Part 1 of the multipart window is staged, not applied, so it fires no event.
    assert len(events) == len(ORDER) - 1

    assert float(hass.states.get("sensor.noop_recovery").state) == 83.0  # on-phone score beats the import
    assert hass.states.get("sensor.noop_recovery").attributes["day"] == "2026-12-15"
    assert hass.states.get("sensor.noop_recovery").attributes["source"] == "my-whoop-noop"
    assert float(hass.states.get("sensor.noop_sleep_efficiency").state) == pytest.approx(93.0)
    assert float(hass.states.get("sensor.noop_hrv").state) == 72.5
    assert float(hass.states.get("sensor.noop_strap_battery").state) == 77.0
    assert hass.states.get("sensor.noop_strap_battery").attributes["charging"] is True
    assert hass.states.get("sensor.noop_last_sleep_end").state == "2026-12-15T13:15:00+00:00"
    assert hass.states.get("sensor.noop_last_workout").state == "unknown"  # cleared by the empty window
    assert hass.states.get("sensor.noop_last_push").state != "unknown"

    sauna = hass.states.get("switch.noop_did_you_use_a_sauna")
    assert sauna.state == "off" and sauna.attributes["answered"] is False  # cleared in NOOP (batch 08)
    caffeine = hass.states.get("switch.noop_caffeine_mg")  # created when first seen in a push
    assert caffeine.state == "on" and caffeine.attributes["value"] == 200.0

    # Retrying any batch is harmless and returns the identical acknowledgement.
    again = await post(client, (FIXTURES / "03_journal.ndjson").read_bytes())
    assert again.status == 200


async def test_journal_round_trip(hass: HomeAssistant, setup) -> None:
    client, notify_calls, _ = setup
    assert (await post(client, (FIXTURES / "03_journal.ndjson").read_bytes())).status == 200
    assert (await post(client, (FIXTURES / "08_journal_after_clear.ndjson").read_bytes())).status == 200
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.noop_did_you_use_a_sauna"}, blocking=True
    )
    assert len(notify_calls) == 1
    payload, signature = decode_intent(notify_calls[0])
    assert signature == sign(derive_key(TOKEN), payload)
    body = json.loads(payload)
    assert body["op"] == "set" and body["yes"] is True and body["day"] == "2026-12-15"
    assert body["question"] == "Did you use a sauna?" and "notes" not in body
    state = hass.states.get("switch.noop_did_you_use_a_sauna")
    assert state.state == "on" and state.attributes["pending"] is True
    assert hass.states.get("sensor.noop_journal_entries_pending").state == "1"

    # NOOP saves it and pushes its journal window back: the pending entry is confirmed.
    echoed = journal_window(
        [("2026-12-15", "Caffeine (mg)", True, 200.0), ("2026-12-15", "Did you use a sauna?", True, None)],
        rid="33333333-3333-5333-8333-333333333333", batch_id="44444444-4444-5444-8444-444444444444",
    )
    assert (await post(client, echoed)).status == 200
    await hass.async_block_till_done()
    state = hass.states.get("switch.noop_did_you_use_a_sauna")
    assert state.state == "on" and state.attributes["pending"] is False and state.attributes["answered"] is True
    assert hass.states.get("sensor.noop_journal_entries_pending").state == "0"

    await hass.services.async_call(
        DOMAIN, "log_journal",
        {"question": "caffeine  (MG)", "value": 150, "notes": "", "day": "2026-12-14"}, blocking=True,
    )
    body = json.loads(decode_intent(notify_calls[1])[0])
    assert body == {"v": 1, "op": "set", "day": "2026-12-14", "question": "caffeine (MG)", "yes": True,
                    "value": 150.0, "notes": "", "ts": body["ts"]}
    await hass.services.async_call(DOMAIN, "clear_journal", {"question": "Did you use a sauna?"}, blocking=True)
    body = json.loads(decode_intent(notify_calls[2])[0])
    assert set(body) == {"v", "op", "day", "question", "ts"} and body["op"] == "delete"


async def test_unconfirmed_entries_expire_with_an_event(hass: HomeAssistant, setup, freezer) -> None:
    _, notify_calls, _ = setup
    events = async_capture_events(hass, "noop_push_journal_unconfirmed")
    await hass.services.async_call(DOMAIN, "log_journal", {"question": "Did you feel stressed?"}, blocking=True)
    assert hass.states.get("switch.noop_did_you_feel_stressed").state == "on"
    freezer.tick(dt.timedelta(minutes=31))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert len(events) == 1 and events[0].data["question"] == "Did you feel stressed?"
    assert hass.states.get("switch.noop_did_you_feel_stressed").state == "off"


async def test_refusals(hass: HomeAssistant, setup) -> None:
    client, _, _ = setup
    body = (FIXTURES / "03_journal.ndjson").read_bytes()
    unauth = await client.post("/api/noop_push", data=body)
    assert unauth.status == 401
    # The web server decodes gzip (and refuses encodings it cannot decode) before the view runs;
    # an encoding it passes through untouched is refused by the view.
    odd = await client.post("/api/noop_push", data=body, headers=auth(**{"Content-Encoding": "x-unknown"}))
    assert odd.status == 415 and (await odd.json())["code"] == "unsupported_content_encoding"
    identity = await post(client, body, gzipped=False)
    assert identity.status == 200
    tampered = body.replace(b'"answeredYes":true', b'"answeredYes":false', 1)
    conflict = await post(client, tampered)
    assert conflict.status == 409 and (await conflict.json())["code"] == "batch_id_conflict"
    not_advertised = body.replace(b'"stream":"journal"', b'"stream":"hrSample"', 1)
    assert (await post(client, not_advertised)).status == 422


async def test_journal_needs_a_notify_service(hass: HomeAssistant, hass_client_no_auth) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={"token": TOKEN, "notify_service": "", "app_package": "x"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    from homeassistant.exceptions import ServiceValidationError

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "log_journal", {"question": "Did you use a sauna?"}, blocking=True)


async def test_state_survives_restart(hass: HomeAssistant, setup, hass_storage) -> None:
    client, _, entry = setup
    assert (await post(client, (FIXTURES / "01_daily_noop.ndjson").read_bytes())).status == 200
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert stored["receiverStateId"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.noop_recovery").state) == 83.0
    response = await client.get("/api/noop_push", headers=auth())
    assert (await response.json())["receiverStateId"] == stored["receiverStateId"]


async def test_log_water_sends_signed_hydration_entries(hass: HomeAssistant, setup) -> None:
    _, notify_calls, _ = setup
    await hass.services.async_call(DOMAIN, "log_water", {"amount": 8}, blocking=True)
    await hass.services.async_call(DOMAIN, "log_water", {"amount": -8}, blocking=True)
    await hass.services.async_call(DOMAIN, "log_water", {"amount": 500, "unit": "ml", "day": "2026-12-14"}, blocking=True)
    bodies = []
    for call in notify_calls:
        payload, signature = decode_intent(call)
        assert signature == sign(derive_key(TOKEN), payload)
        bodies.append(json.loads(payload))
    assert [(b["op"], b["day"], b["ml"]) for b in bodies] == [
        ("water", "2026-12-15", 237), ("water", "2026-12-15", -237), ("water", "2026-12-14", 500)
    ]
    assert len({b["id"] for b in bodies}) == 3  # every entry has its own id
    assert set(bodies[0]) == {"v", "op", "day", "ml", "id", "ts"}
    from homeassistant.exceptions import ServiceValidationError
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "log_water", {"amount": 0}, blocking=True)
    assert hass.states.get("sensor.noop_journal_entries_pending").state == "0"  # water is not tracked as pending


async def test_workout_minutes_today(hass: HomeAssistant, setup, freezer) -> None:
    client, _, _ = setup
    workout = (FIXTURES / "05_workout.ndjson").read_bytes()  # a 60 min run, 08:00 local on 2026-12-15
    assert (await post(client, workout)).status == 200
    await hass.async_block_till_done()
    state = hass.states.get("sensor.noop_workout_minutes_today")
    assert float(state.state) == 60
    assert state.attributes["workouts"] == 1 and state.attributes["sports"] == ["running"]
    assert state.attributes["energy_kcal"] == 540

    # The same run arriving again (here: a retry) is still one workout.
    assert (await post(client, workout)).status == 200
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.noop_workout_minutes_today").state) == 60

    # Next day: yesterday's run no longer counts once the day rolls over.
    freezer.move_to("2026-12-16T07:00:06+00:00")  # 00:00:06 local
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.noop_workout_minutes_today").state) == 0
