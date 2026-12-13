"""Setup, re-login and options screens."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import ShomeApi, ShomeAuthError, ShomeError, ShomeLocked, hash_password
from .const import (
    CONF_ENABLE_DOOR,
    CONF_PASSWORD_HASH,
    CONF_SCAN_INTERVAL,
    CONF_USER_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class ShomeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the sHome account."""

    VERSION = 1

    async def _check(self, user_id: str, password_hash: str) -> dict[str, str]:
        api = ShomeApi(async_create_clientsession(self.hass), user_id, password_hash)
        try:
            await api.login()
        except ShomeAuthError:
            return {"base": "invalid_auth"}
        except ShomeLocked:
            return {"base": "locked"}
        except ShomeError:
            return {"base": "cannot_connect"}
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            user_id = user_input[CONF_USER_ID].strip()
            await self.async_set_unique_id(user_id)
            self._abort_if_unique_id_configured()
            password_hash = hash_password(user_input[CONF_PASSWORD])
            errors = await self._check(user_id, password_hash)
            if not errors:
                return self.async_create_entry(
                    title="sHome 월패드",
                    data={CONF_USER_ID: user_id, CONF_PASSWORD_HASH: password_hash},
                )
        schema = vol.Schema({vol.Required(CONF_USER_ID): str, vol.Required(CONF_PASSWORD): PASSWORD})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            password_hash = hash_password(user_input[CONF_PASSWORD])
            errors = await self._check(entry.data[CONF_USER_ID], password_hash)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD_HASH: password_hash}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ShomeOptionsFlow()


class ShomeOptionsFlow(OptionsFlow):
    """Poll interval and the opt-in door button."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL)),
                vol.Required(CONF_ENABLE_DOOR, default=options.get(CONF_ENABLE_DOOR, False)): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
