"""Floor heating and air conditioning."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import COOL, HEAT, TEMP_RANGE
from .coordinator import ShomeConfigEntry, ShomeCoordinator
from .entity import ShomeEntity, add_devices


async def async_setup_entry(
    hass: HomeAssistant, entry: ShomeConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_devices(entry, async_add_entities, (HEAT, COOL), ShomeClimate)


class ShomeClimate(ShomeEntity, ClimateEntity):
    """One heating zone or air conditioner."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: ShomeCoordinator, key: str) -> None:
        super().__init__(coordinator, key)
        kind = self.device.kind
        self._active_mode = HVACMode.HEAT if kind == HEAT else HVACMode.COOL
        self._attr_hvac_modes = [HVACMode.OFF, self._active_mode]
        self._attr_min_temp, self._attr_max_temp = TEMP_RANGE[kind]

    @property
    def hvac_mode(self) -> HVACMode | None:
        if self.device.on is None:
            return None
        return self._active_mode if self.device.on else HVACMode.OFF

    @property
    def native_current_temperature(self) -> float | None:
        return self.device.current

    @property
    def native_target_temperature(self) -> float | None:
        return self.device.target

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        device, on = self.device, hvac_mode != HVACMode.OFF
        await self.coordinator.async_command(
            device, self.coordinator.api.set_power(device, on), on=on
        )

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(self._active_mode)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (mode := kwargs.get("hvac_mode")) is not None:
            await self.async_set_hvac_mode(mode)
        if (value := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        device, degrees = self.device, round(value)
        await self.coordinator.async_command(
            device, self.coordinator.api.set_temperature(device, degrees), target=float(degrees)
        )
