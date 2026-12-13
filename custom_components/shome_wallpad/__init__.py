"""The sHome wallpad integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import ShomeApi
from .const import CONF_PASSWORD_HASH, CONF_USER_ID
from .coordinator import ShomeConfigEntry, ShomeCoordinator

PLATFORMS = [Platform.BUTTON, Platform.CLIMATE, Platform.LIGHT, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: ShomeConfigEntry) -> bool:
    api = ShomeApi(
        async_create_clientsession(hass),
        entry.data[CONF_USER_ID],
        entry.data[CONF_PASSWORD_HASH],
    )
    coordinator = ShomeCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ShomeConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ShomeConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
