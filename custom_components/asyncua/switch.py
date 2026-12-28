"""Platform for switch integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import AsyncuaCoordinator, AsyncuaEntity
from .const import (
    CONF_SWITCHES,
    CONF_NODE_DEVICE_IDENTIFIER,
    CONF_NODE_DEVICE_MANUFACTURER,
    CONF_NODE_DEVICE_MODEL,
    CONF_NODE_DEVICE_NAME,
    CONF_NODE_HUB,
    CONF_NODE_ICON,
    CONF_NODE_ICON_OFF,
    CONF_NODE_ICON_ON,
    CONF_NODE_ID,
    CONF_NODE_NAME,
    CONF_NODE_SWITCH_DI,
    CONF_NODE_UNIQUE_ID,
    CONF_NODES,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

NODE_SCHEMA = {
    CONF_NODES: [
        {
            vol.Required(CONF_NODE_HUB): cv.string,
            vol.Required(CONF_NODE_NAME): cv.string,
            vol.Required(CONF_NODE_ID): cv.string,
            vol.Optional(CONF_NODE_DEVICE_IDENTIFIER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MANUFACTURER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MODEL): cv.string,
            vol.Optional(CONF_NODE_DEVICE_NAME): cv.string,
            vol.Optional(CONF_NODE_ICON): cv.icon,
            vol.Optional(CONF_NODE_ICON_OFF): cv.icon,
            vol.Optional(CONF_NODE_ICON_ON): cv.icon,
            vol.Optional(CONF_NODE_SWITCH_DI): cv.string,
            vol.Optional(CONF_NODE_UNIQUE_ID): cv.string,
        }
    ]
}

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(
    schema=NODE_SCHEMA,
    extra=vol.ALLOW_EXTRA,
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up asyncua_switch coordinator_nodes."""
    await _async_setup_nodes(
        hass=hass,
        nodes=config[CONF_NODES],
        async_add_entities=async_add_entities,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up asyncua switches from a config entry."""
    nodes: list[dict[str, str]] = []
    for section in entry.data.get(CONF_SWITCHES, []):
        nodes.extend(section.get(CONF_NODES, []))
    await _async_setup_nodes(
        hass=hass,
        nodes=nodes,
        async_add_entities=async_add_entities,
    )


async def _async_setup_nodes(
    hass: HomeAssistant,
    nodes: list[dict[str, str]],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up asyncua switch entities from node configs."""
    coordinator_nodes: dict[str, list[dict[str, str]]] = {}
    coordinators: dict[str, AsyncuaCoordinator] = {}
    asyncua_switches: list = []

    for _idx_node, val_node in enumerate(nodes):
        if val_node[CONF_NODE_HUB] not in coordinator_nodes:
            coordinator_nodes[val_node[CONF_NODE_HUB]] = []
        coordinator_nodes[val_node[CONF_NODE_HUB]].append(val_node)

    for key_coordinator, val_coordinator in coordinator_nodes.items():
        # Get the respective asyncua coordinator
        if key_coordinator not in hass.data[DOMAIN]:
            raise ConfigEntryError(
                f"Asyncua hub {key_coordinator} not found. Specify a valid asyncua hub in the configuration."
            )
        coordinators[key_coordinator] = hass.data[DOMAIN][key_coordinator]
        coordinators[key_coordinator].add_sensors(sensors=val_coordinator)
        hass.async_create_task(coordinators[key_coordinator].async_request_refresh())

        for _idx_sensor, val_sensor in enumerate(val_coordinator):
            asyncua_switches.append(
                AsyncuaSwitch(
                    coordinator=coordinators[key_coordinator],
                    name=val_sensor[CONF_NODE_NAME],
                    hub=val_sensor[CONF_NODE_HUB],
                    node_id=val_sensor[CONF_NODE_ID],
                    addr_di=val_sensor.get(CONF_NODE_SWITCH_DI),
                    unique_id=val_sensor.get(CONF_NODE_UNIQUE_ID),
                    device_identifier=val_sensor.get(CONF_NODE_DEVICE_IDENTIFIER),
                    device_manufacturer=val_sensor.get(CONF_NODE_DEVICE_MANUFACTURER),
                    device_model=val_sensor.get(CONF_NODE_DEVICE_MODEL),
                    device_name=val_sensor.get(CONF_NODE_DEVICE_NAME),
                    icon=val_sensor.get(CONF_NODE_ICON),
                    icon_off=val_sensor.get(CONF_NODE_ICON_OFF),
                    icon_on=val_sensor.get(CONF_NODE_ICON_ON),
                )
            )
    async_add_entities(asyncua_switches)
    for idx_switch, val_switch in enumerate(asyncua_switches):
        _LOGGER.debug("Initialized switch %s - %s", idx_switch, val_switch.attr_name)


class AsyncuaSwitch(SwitchEntity, AsyncuaEntity):
    """A switch implementation for Asyncua OPCUA nodes."""

    def __init__(
        self,
        coordinator: AsyncuaCoordinator,
        name: str,
        hub: str,
        node_id: str,
        addr_di: str | None = None,
        unique_id: str | None = None,
        device_identifier: str | None = None,
        device_manufacturer: str | None = None,
        device_model: str | None = None,
        device_name: str | None = None,
        icon: str | None = None,
        icon_off: str | None = None,
        icon_on: str | None = None,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator=coordinator)
        self._attr_name = name
        self._attr_unique_id = (
            unique_id if unique_id is not None else f"{DOMAIN}.{hub}.{node_id}"
        )
        self._attr_device_class = SwitchDeviceClass.SWITCH
        if device_identifier is not None:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, device_identifier)},
                manufacturer=device_manufacturer,
                model=device_model,
                name=device_name if device_name is not None else device_identifier,
            )
        self._attr_is_on: bool | None
        self._icon = icon
        self._icon_off = icon_off
        self._icon_on = icon_on
        self._hub = hub
        self._coordinator = coordinator
        self._node_id = node_id
        self._addr_di = addr_di if addr_di is not None else node_id

    @property
    def attr_name(self):
        """Return __attr_name variable."""
        return self._attr_name

    @property
    def is_on(self) -> bool | None:
        """Check if OPCUA connection is available, set availability state to unavailable on connection error."""
        self._attr_is_on = (self.coordinator.data or {}).get(self._attr_name)
        return self._attr_is_on

    @property
    def icon(self) -> str | None:
        """Return the icon for the current switch state."""
        if self.is_on is True and self._icon_on is not None:
            return self._icon_on
        if self.is_on is False and self._icon_off is not None:
            return self._icon_off
        return self._icon

    async def _async_set_value(self, val: bool = None, **kwargs) -> None:
        """Set boolean value to node then execute refresh to get updated DI value."""
        if val is not None:
            await self.coordinator.hub.set_value(
                nodeid=self._node_id,
                value=val,
                **kwargs,
            )
            self._attr_is_on = val
        await self.coordinator.async_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        await self._async_set_value(val=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self._async_set_value(val=False)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle update of the data."""
        self._attr_is_on = (self.coordinator.data or {}).get(self._attr_name)
        self.async_write_ha_state()
