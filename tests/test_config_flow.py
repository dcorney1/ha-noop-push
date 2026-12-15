"""Config and options flow."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import async_mock_service

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.noop_push.const import DOMAIN


async def test_user_flow_creates_entry_with_token(hass: HomeAssistant) -> None:
    async_mock_service(hass, "notify", "mobile_app_phone")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"notify_service": "mobile_app_missing", "app_package": "com.noop.whoop.staging"}
    )
    assert result["errors"] == {"notify_service": "notify_not_found"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"notify_service": "mobile_app_phone", "app_package": "com.noop.whoop.staging"}
    )
    assert result["step_id"] == "token"
    token = result["description_placeholders"]["token"]
    assert len(token) >= 40
    assert result["description_placeholders"]["url"].endswith("/api/noop_push")

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "token": token, "notify_service": "notify.mobile_app_phone", "app_package": "com.noop.whoop.staging"
    }

    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert again["type"] is FlowResultType.ABORT


async def test_options_flow_can_rotate_token(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"notify_service": "", "app_package": "p"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    entry = result["result"]
    old = entry.data["token"]
    await hass.async_block_till_done()

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    flow = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"notify_service": "", "app_package": "p2", "regenerate_token": True}
    )
    assert flow["step_id"] == "token" and flow["description_placeholders"]["token"] != old
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["app_package"] == "p2" and entry.data["token"] != old
