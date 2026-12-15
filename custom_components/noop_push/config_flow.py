"""Config and options flow for NOOP Push."""

from __future__ import annotations

import secrets
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .const import (
    API_PATH,
    CONF_APP_PACKAGE,
    CONF_NOTIFY_SERVICE,
    CONF_REGENERATE_TOKEN,
    CONF_TOKEN,
    DEFAULT_APP_PACKAGE,
    DOMAIN,
)


def _normalise_service(value: str) -> str:
    value = (value or "").strip()
    return value if not value or value.startswith("notify.") else f"notify.{value}"


def _validate(hass: HomeAssistant, user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    service = _normalise_service(user_input.get(CONF_NOTIFY_SERVICE, ""))
    if service and not hass.services.has_service("notify", service.removeprefix("notify.")):
        errors[CONF_NOTIFY_SERVICE] = "notify_not_found"
    if not user_input.get(CONF_APP_PACKAGE, "").strip():
        errors[CONF_APP_PACKAGE] = "package_required"
    return errors


def _placeholders(hass: HomeAssistant, token: str) -> dict[str, str]:
    try:
        base = get_url(hass, allow_cloud=True)
    except NoURLAvailableError:
        base = "http://<home-assistant-ip>:8123"
    return {"url": f"{base}{API_PATH}", "token": token}


def _schema(defaults: dict[str, Any], *, options: bool = False) -> vol.Schema:
    fields: dict[Any, Any] = {
        vol.Optional(CONF_NOTIFY_SERVICE, default=defaults.get(CONF_NOTIFY_SERVICE, "")): str,
        vol.Required(CONF_APP_PACKAGE, default=defaults.get(CONF_APP_PACKAGE, DEFAULT_APP_PACKAGE)): str,
    }
    if options:
        fields[vol.Optional(CONF_REGENERATE_TOKEN, default=False)] = bool
    return vol.Schema(fields)


class NoopPushConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the receiver and its bearer token."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate(self.hass, user_input)
            if not errors:
                self._data = {
                    CONF_TOKEN: secrets.token_urlsafe(32),
                    CONF_NOTIFY_SERVICE: _normalise_service(user_input.get(CONF_NOTIFY_SERVICE, "")),
                    CONF_APP_PACKAGE: user_input[CONF_APP_PACKAGE].strip(),
                }
                return await self.async_step_token()
        return self.async_show_form(
            step_id="user", data_schema=_schema(user_input or {}), errors=errors
        )

    async def async_step_token(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="NOOP", data=self._data)
        return self.async_show_form(
            step_id="token",
            data_schema=vol.Schema({}),
            description_placeholders=_placeholders(self.hass, self._data[CONF_TOKEN]),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return NoopPushOptionsFlow()


class NoopPushOptionsFlow(OptionsFlow):
    """Change the phone, the app package, or rotate the token."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = {**self.config_entry.data, **self.config_entry.options}
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate(self.hass, user_input)
            if not errors:
                if user_input.get(CONF_REGENERATE_TOKEN):
                    self.hass.config_entries.async_update_entry(
                        self.config_entry,
                        data={**self.config_entry.data, CONF_TOKEN: secrets.token_urlsafe(32)},
                    )
                self._options = {
                    CONF_NOTIFY_SERVICE: _normalise_service(user_input.get(CONF_NOTIFY_SERVICE, "")),
                    CONF_APP_PACKAGE: user_input[CONF_APP_PACKAGE].strip(),
                }
                return await self.async_step_token()
        return self.async_show_form(
            step_id="init", data_schema=_schema(user_input or current, options=True), errors=errors
        )

    async def async_step_token(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=self._options)
        return self.async_show_form(
            step_id="token",
            data_schema=vol.Schema({}),
            description_placeholders=_placeholders(self.hass, self.config_entry.data[CONF_TOKEN]),
        )
