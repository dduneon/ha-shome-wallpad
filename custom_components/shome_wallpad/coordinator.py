"""Polling and control for the sHome wallpad integration."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import Device, ShomeApi, ShomeAuthError, ShomeError, Snapshot
from .const import CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)

HOLD_SECONDS = 7

type ShomeConfigEntry = ConfigEntry[ShomeCoordinator]


class ShomeCoordinator(DataUpdateCoordinator[Snapshot]):
    """Polls the cloud and shows commanded values until the panel catches up."""

    config_entry: ShomeConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ShomeConfigEntry, api: ShomeApi) -> None:
        seconds = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=seconds),
        )
        self.api = api
        self._pending: dict[str, tuple[float, dict[str, Any]]] = {}
        self._cancel_read_back: Callable[[], None] | None = None

    async def _async_update_data(self) -> Snapshot:
        try:
            snapshot = await self.api.poll(self.data)
        except ShomeAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ShomeError as err:
            raise UpdateFailed(str(err)) from err
        return self._apply_pending(snapshot)

    def _apply_pending(self, snapshot: Snapshot) -> Snapshot:
        devices = dict(snapshot.devices)
        for key, (until, values) in list(self._pending.items()):
            device = devices.get(key)
            if device is None or time.monotonic() >= until:
                del self._pending[key]
                continue
            devices[key] = replace(device, **values)
        return replace(snapshot, devices=devices)

    async def async_command(self, device: Device, command: Awaitable[None], **values: Any) -> None:
        """Send a command, show the expected result, then read back the real state."""
        try:
            await command
        except ShomeAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(str(err)) from err
        except ShomeError as err:
            raise HomeAssistantError(str(err)) from err
        if not values:
            return
        until, held = self._pending.get(device.key, (0, {}))
        if time.monotonic() >= until:
            held = {}
        self._pending[device.key] = (time.monotonic() + HOLD_SECONDS, {**held, **values})
        self.data = self._apply_pending(self.data)
        self.async_update_listeners()
        self._cancel_timer()
        self._cancel_read_back = async_call_later(
            self.hass, HOLD_SECONDS + 1, self._async_read_back
        )

    async def _async_read_back(self, _now: Any) -> None:
        self._cancel_read_back = None
        await self.async_request_refresh()

    @callback
    def _cancel_timer(self) -> None:
        if self._cancel_read_back:
            self._cancel_read_back()
            self._cancel_read_back = None

    async def async_shutdown(self) -> None:
        self._cancel_timer()
        await super().async_shutdown()
