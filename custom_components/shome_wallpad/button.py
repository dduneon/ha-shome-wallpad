"""Front door button. A button, not a lock, because the cloud never reports the lock state."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import DOOR
from .const import CONF_ENABLE_DOOR
from .coordinator import ShomeConfigEntry, ShomeCoordinator
from .entity import ShomeEntity, add_devices


async def async_setup_entry(
    hass: HomeAssistant, entry: ShomeConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    if entry.options.get(CONF_ENABLE_DOOR, False):
        add_devices(entry, async_add_entities, (DOOR,), ShomeDoorButton)


class ShomeDoorButton(ShomeEntity, ButtonEntity):
    """Opens the front door."""

    _attr_icon = "mdi:door-open"

    def __init__(self, coordinator: ShomeCoordinator, key: str) -> None:
        super().__init__(coordinator, key)
        self._attr_name = f"{self.device.name} 열기"

    async def async_press(self) -> None:
        device = self.device
        await self.coordinator.async_command(device, self.coordinator.api.open_door(device))
