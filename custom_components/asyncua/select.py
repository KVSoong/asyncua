"""Platform for select integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import AsyncuaCoordinator, AsyncuaEntity
from .const import (
    CONF_NODE_DEVICE_IDENTIFIER,
    CONF_NODE_DEVICE_MANUFACTURER,
    CONF_NODE_DEVICE_MODEL,
    CONF_NODE_DEVICE_NAME,
    CONF_NODE_HUB,
    CONF_NODE_ICON,
    CONF_NODE_ID,
    CONF_NODE_NAME,
    CONF_NODE_OPTIONS,
    CONF_NODE_UNIQUE_ID,
    CONF_NODE_VALUE_MAP,
    CONF_NODE_WRITE_MAP,
    CONF_NODES,
    CONF_SELECTS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

NODE_SCHEMA = {
    CONF_NODES: [
        {
            vol.Required(CONF_NODE_HUB): cv.string,
            vol.Required(CONF_NODE_NAME): cv.string,
            vol.Required(CONF_NODE_ID): cv.string,
            vol.Required(CONF_NODE_OPTIONS): vol.All(cv.ensure_list, [cv.string]),
            vol.Required(CONF_NODE_VALUE_MAP): {cv.string: cv.string},
            vol.Required(CONF_NODE_WRITE_MAP): {cv.string: vol.Any(int, float, str)},
            vol.Optional(CONF_NODE_DEVICE_IDENTIFIER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MANUFACTURER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MODEL): cv.string,
            vol.Optional(CONF_NODE_DEVICE_NAME): cv.string,
            vol.Optional(CONF_NODE_ICON): cv.icon,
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
    """Set up asyncua selects from YAML platform config."""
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
    """Set up asyncua selects from a config entry."""
    nodes: list[dict[str, Any]] = []
    for section in entry.data.get(CONF_SELECTS, []):
        nodes.extend(section.get(CONF_NODES, []))
    await _async_setup_nodes(
        hass=hass,
        nodes=nodes,
        async_add_entities=async_add_entities,
    )


async def _async_setup_nodes(
    hass: HomeAssistant,
    nodes: list[dict[str, Any]],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up asyncua select entities from node configs."""
    coordinator_nodes: dict[str, list[dict[str, Any]]] = {}
    coordinators: dict[str, AsyncuaCoordinator] = {}
    asyncua_selects: list = []

    for _idx_node, val_node in enumerate(nodes):
        if val_node[CONF_NODE_HUB] not in coordinator_nodes:
            coordinator_nodes[val_node[CONF_NODE_HUB]] = []
        coordinator_nodes[val_node[CONF_NODE_HUB]].append(val_node)

    for key_coordinator, val_coordinator in coordinator_nodes.items():
        if key_coordinator not in hass.data[DOMAIN]:
            raise ConfigEntryError(
                f"Asyncua hub {key_coordinator} not found. Specify a valid asyncua hub in the configuration."
            )
        coordinators[key_coordinator] = hass.data[DOMAIN][key_coordinator]
        coordinators[key_coordinator].add_sensors(sensors=val_coordinator)
        hass.async_create_task(coordinators[key_coordinator].async_request_refresh())

        for _idx_sensor, val_sensor in enumerate(val_coordinator):
            asyncua_selects.append(
                AsyncuaSelect(
                    coordinator=coordinators[key_coordinator],
                    name=val_sensor[CONF_NODE_NAME],
                    unique_id=val_sensor.get(CONF_NODE_UNIQUE_ID),
                    hub=val_sensor[CONF_NODE_HUB],
                    node_id=val_sensor[CONF_NODE_ID],
                    options=val_sensor[CONF_NODE_OPTIONS],
                    value_map=val_sensor[CONF_NODE_VALUE_MAP],
                    write_map=val_sensor[CONF_NODE_WRITE_MAP],
                    device_identifier=val_sensor.get(CONF_NODE_DEVICE_IDENTIFIER),
                    device_manufacturer=val_sensor.get(CONF_NODE_DEVICE_MANUFACTURER),
                    device_model=val_sensor.get(CONF_NODE_DEVICE_MODEL),
                    device_name=val_sensor.get(CONF_NODE_DEVICE_NAME),
                    icon=val_sensor.get(CONF_NODE_ICON),
                )
            )
    async_add_entities(new_entities=asyncua_selects)


class AsyncuaSelect(AsyncuaEntity, SelectEntity):
    """A select implementation for writable Asyncua OPCUA nodes."""

    def __init__(
        self,
        coordinator: AsyncuaCoordinator,
        name: str,
        hub: str,
        node_id: str,
        options: list[str],
        value_map: dict[str, str],
        write_map: dict[str, Any],
        unique_id: str | None = None,
        device_identifier: str | None = None,
        device_manufacturer: str | None = None,
        device_model: str | None = None,
        device_name: str | None = None,
        icon: str | None = None,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator=coordinator)
        self._attr_name = name
        self._attr_unique_id = (
            unique_id if unique_id is not None else f"{DOMAIN}.{hub}.{node_id}"
        )
        self._attr_options = options
        self._attr_current_option = self._parse_coordinator_data(coordinator.data)
        self._attr_icon = icon
        if device_identifier is not None:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, device_identifier)},
                manufacturer=device_manufacturer,
                model=device_model,
                name=device_name if device_name is not None else device_identifier,
            )
        self._node_id = node_id
        self._value_map = value_map
        self._write_map = write_map

    @property
    def current_option(self) -> str | None:
        """Return the current selected option."""
        return self._parse_coordinator_data(self.coordinator.data)

    def _parse_coordinator_data(self, coordinator_data: dict[str, Any]) -> str | None:
        """Parse the value from the mapped coordinator."""
        if coordinator_data is None:
            return None
        value = coordinator_data.get(self._attr_name)
        return self._value_map.get(str(value))

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        if option not in self._write_map:
            raise ValueError(f"Invalid option {option}")
        await self.coordinator.hub.set_value(
            nodeid=self._node_id,
            value=self._write_map[option],
        )
        await self.coordinator.async_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle update of the data."""
        self._attr_current_option = self._parse_coordinator_data(
            coordinator_data=self.coordinator.data,
        )
        self.async_write_ha_state()
