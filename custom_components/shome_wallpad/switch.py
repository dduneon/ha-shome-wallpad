"""Wall outlets (older homes) and the all-lights switch by the door (newer homes)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import MASTER, OUTLET
from .coordinator import ShomeConfigEntry
from .entity import ShomeEntity, add_devices


async def async_setup_entry(
    hass: HomeAssistant, entry: ShomeConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_devices(entry, async_add_entities, (OUTLET,), ShomeOutlet)
    add_devices(entry, async_add_entities, (MASTER,), ShomeMasterSwitch)


class ShomeSwitch(ShomeEntity, SwitchEntity):
    """Something that can be switched on and off."""

    @property
    def is_on(self) -> bool | None:
        return self.device.on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def _set(self, on: bool) -> None:
        device = self.device
        await self.coordinator.async_command(
            device, self.coordinator.api.set_power(device, on), on=on
        )


class ShomeOutlet(ShomeSwitch):
    """A wall outlet."""

    _attr_device_class = SwitchDeviceClass.OUTLET


class ShomeMasterSwitch(ShomeSwitch):
    """The entrance switch: off turns all lights off."""

    _attr_icon = "mdi:lightbulb-group"
