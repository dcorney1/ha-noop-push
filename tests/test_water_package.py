"""The M5Dial water tracker's Home Assistant package (examples/water-tracker/homeassistant)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import yaml
from pytest_homeassistant_custom_component.common import async_fire_time_changed, async_mock_service

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

PACKAGE = Path(__file__).parents[1] / "examples/water-tracker/homeassistant/noop_water.yaml"


async def setup_package(hass: HomeAssistant, freezer, extra_automations=()):
    await hass.config.async_set_time_zone("America/Denver")
    freezer.move_to("2026-12-15T21:00:00+00:00")  # 14:00 local, halfway through 07:00-21:00
    water = async_mock_service(hass, "noop_push", "log_water")
    config = yaml.safe_load(PACKAGE.read_text())
    config["automation"] = config["automation"] + list(extra_automations)
    for domain in ("input_number", "template", "script", "automation"):
        assert await async_setup_component(hass, domain, {domain: config[domain]})
    await hass.async_block_till_done()
    return water


async def step(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(50):
        await asyncio.sleep(0)


def oz(hass: HomeAssistant) -> float:
    return float(hass.states.get("input_number.water_today_oz").state)


async def test_logging_undo_and_noop(hass: HomeAssistant, freezer) -> None:
    water = await setup_package(hass, freezer)
    await step(hass)
    assert float(hass.states.get("sensor.water_expected_by_now").state) == 32
    assert hass.states.get("binary_sensor.water_behind_schedule").state == "on"

    for _ in range(3):
        await hass.services.async_call("script", "water_log", {"amount": 8}, blocking=True)
    assert oz(hass) == 24
    await hass.services.async_call("script", "water_undo", {}, blocking=True)
    assert oz(hass) == 16
    await hass.services.async_call("script", "water_undo", {}, blocking=True)  # only the last entry undoes
    assert oz(hass) == 16
    await hass.services.async_call("script", "water_log", {"amount": 16}, blocking=True)
    await step(hass)
    assert oz(hass) == 32
    assert hass.states.get("binary_sensor.water_behind_schedule").state == "off"
    # Every entry, and the undo, went to NOOP's Hydration tracker as it happened.
    assert [(c.data["amount"], c.data["unit"]) for c in water] == [(8, "oz")] * 3 + [(-8, "oz"), (16, "oz")]


async def test_midnight_starts_a_new_day(hass: HomeAssistant, freezer) -> None:
    water = await setup_package(hass, freezer)
    await hass.services.async_call("script", "water_log", {"amount": 8}, blocking=True)
    freezer.move_to("2026-12-16T07:00:00+00:00")  # midnight local
    await step(hass)
    assert oz(hass) == 0
    await hass.services.async_call("script", "water_undo", {}, blocking=True)  # nothing to undo today
    assert oz(hass) == 0 and len(water) == 1


async def test_count_continues_when_the_phone_cannot_be_reached(hass: HomeAssistant, freezer) -> None:
    from homeassistant.exceptions import HomeAssistantError

    await setup_package(hass, freezer)

    async def unreachable(call):
        raise HomeAssistantError("Could not send the entry to NOOP")

    hass.services.async_register("noop_push", "log_water", unreachable)
    await hass.services.async_call("script", "water_log", {"amount": 8}, blocking=True)
    assert oz(hass) == 8


REMOTE = Path(__file__).parents[1] / "examples/water-tracker/homeassistant/noop_water_remote.yaml"
WEBHOOK = "test-water-dial-webhook-0123456789"


class _SecretLoader(yaml.SafeLoader):
    pass


_SecretLoader.add_constructor("!secret", lambda loader, node: WEBHOOK)


async def test_remote_dial_webhook_and_status(hass: HomeAssistant, freezer, hass_client_no_auth) -> None:
    assert await async_setup_component(hass, "webhook", {})
    remote = yaml.load(REMOTE.read_text(), Loader=_SecretLoader)
    water = await setup_package(hass, freezer, remote["automation"])
    client = await hass_client_no_auth()

    async def post(body):
        response = await client.post(f"/api/webhook/{WEBHOOK}", json=body)
        assert response.status == 200
        for _ in range(50):
            await asyncio.sleep(0)

    await post({"action": "log", "amount": "8"})
    await post({"action": "log", "amount": 16})
    assert oz(hass) == 24
    await post({"action": "undo"})
    assert oz(hass) == 8
    await post({"action": "log", "amount": 500})   # out of range: ignored
    await post({"action": "drop_table"})            # unknown: ignored
    assert oz(hass) == 8
    assert [c.data["amount"] for c in water] == [8, 16, -16]

    # What the dial actually sends: action/amount in the query string, body not marked as JSON.
    async def post_query(query, data=b""):
        response = await client.post(f"/api/webhook/{WEBHOOK}?{query}", data=data)
        assert response.status == 200
        for _ in range(50):
            await asyncio.sleep(0)

    await post_query("action=log&amount=8", data=b'{"action":"log","amount":"8"}')
    assert oz(hass) == 16
    await post_query("action=undo")
    assert oz(hass) == 8
    await post_query("action=log&amount=99")       # out of range: ignored
    assert oz(hass) == 8
    assert [c.data["amount"] for c in water] == [8, 16, -16, 8, -8]

    await step(hass)
    status = hass.states.get("sensor.water_dial_status")
    assert float(status.state) == 8
    assert status.attributes["goal"] == 64 and status.attributes["expected"] == 32
    assert status.attributes["behind"] is True


async def test_goal_follows_weight_and_workouts(hass: HomeAssistant, freezer) -> None:
    await setup_package(hass, freezer)

    async def goal() -> float:
        await step(hass)
        await hass.async_block_till_done()
        return float(hass.states.get("input_number.water_goal_oz").state)

    async def set_number(entity: str, value: float) -> None:
        await hass.services.async_call("input_number", "set_value", {"entity_id": entity, "value": value}, blocking=True)

    assert await goal() == 64  # no weight yet: the fixed baseline
    await set_number("input_number.water_body_weight_lb", 180)
    assert await goal() == 90  # 0.5 oz per lb
    hass.states.async_set("sensor.noop_workout_minutes_today", "45")
    assert await goal() == 108  # + 12 oz per 30 min
    await set_number("input_number.water_oz_per_30_min_workout", 16)
    assert await goal() == 114
    hass.states.async_set("sensor.noop_workout_minutes_today", "unavailable")  # NOOP not set up
    assert await goal() == 90

    status = hass.states.get("sensor.water_dial_status")
    hass.states.async_set("sensor.noop_workout_minutes_today", "30")
    await goal()
    status = hass.states.get("sensor.water_dial_status")
    assert status.attributes["goal"] == 106 and status.attributes["workout_extra"] == 16
    # The schedule follows the new goal: halfway through the day, half of it.
    assert float(hass.states.get("sensor.water_expected_by_now").state) == 53
