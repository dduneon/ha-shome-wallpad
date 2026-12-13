"""Shared entity code."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import Device
from .const import DOMAIN
from .coordinator import ShomeConfigEntry, ShomeCoordinator


class ShomeEntity(CoordinatorEntity[ShomeCoordinator]):
    """An entity backed by one sHome device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ShomeCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = self.device.name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="월패드",
            manufacturer="Samsung SDS / Zigbang",
            model="sHome",
        )

    @property
    def device(self) -> Device:
        return self.coordinator.data.devices[self._key]


def add_devices(
    entry: ShomeConfigEntry,
    async_add_entities: AddEntitiesCallback,
    kinds: tuple[str, ...],
    factory: Callable[[ShomeCoordinator, str], ShomeEntity],
) -> None:
    """Add matching devices now and whenever a later poll finds new ones."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def check() -> None:
        new = [
            key
            for key, device in coordinator.data.devices.items()
            if device.kind in kinds and key not in known
        ]
        known.update(new)
        if new:
            async_add_entities(factory(coordinator, key) for key in new)

    check()
    entry.async_on_unload(coordinator.async_add_listener(check))
