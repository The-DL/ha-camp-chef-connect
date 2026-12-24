"""Base entity for Camp Chef Connect."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .grill import CampChefGrill


class CampChefEntity(Entity):
    """Entity backed by a live grill connection."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, grill: CampChefGrill, key: str) -> None:
        self.grill = grill
        self._attr_unique_id = f"{grill.grill_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, grill.grill_id)},
            manufacturer="Camp Chef",
            name=grill.name,
            model=grill.model_name or grill.model,
            model_id=grill.model if grill.model_name else None,
            sw_version=_firmware(grill),
        )

    @property
    def available(self) -> bool:
        return self.grill.available

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.grill.async_add_listener(self.async_write_ha_state))

    async def _requested_by(self) -> str:
        """Describe who triggered the current service call, for the debug log."""
        ctx = self._context
        if ctx is None:
            return "unknown"
        if ctx.user_id:
            user = await self.hass.auth.async_get_user(ctx.user_id)
            return f"user {user.name if user else ctx.user_id}"
        if ctx.parent_id:
            return f"automation/script (context {ctx.parent_id})"
        return f"context {ctx.id}"


def _firmware(grill: CampChefGrill) -> str | None:
    mcu = grill.state.stm_firmware or grill.info.get("mcuVersion")
    wifi = grill.state.esp_firmware or grill.info.get("wifiVersion")
    if mcu and wifi:
        return f"MCU {mcu} / WiFi {wifi}"
    return mcu or wifi
