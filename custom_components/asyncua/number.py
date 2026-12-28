"""Platform for number integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.number import NumberEntity, NumberMode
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
    ANALOG_DECIMAL_PLACES,
    CONF_NODE_DEVICE_CLASS,
    CONF_NODE_DEVICE_IDENTIFIER,
    CONF_NODE_DEVICE_MANUFACTURER,
    CONF_NODE_DEVICE_MODEL,
    CONF_NODE_DEVICE_NAME,
    CONF_NODE_HUB,
    CONF_NODE_ICON,
    CONF_NODE_ID,
    CONF_NODE_MAX_VALUE,
    CONF_NODE_MIN_VALUE,
    CONF_NODE_NAME,
    CONF_NODE_STEP,
    CONF_NODE_UNIQUE_ID,
    CONF_NODE_UNIT_OF_MEASUREMENT,
    CONF_NODES,
    CONF_NUMBERS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

NODE_SCHEMA = {
    CONF_NODES: [
        {
            vol.Required(CONF_NODE_HUB): cv.string,
            vol.Required(CONF_NODE_NAME): cv.string,
            vol.Required(CONF_NODE_ID): cv.string,
            vol.Optional(CONF_NODE_DEVICE_CLASS): cv.string,
            vol.Optional(CONF_NODE_DEVICE_IDENTIFIER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MANUFACTURER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MODEL): cv.string,
            vol.Optional(CONF_NODE_DEVICE_NAME): cv.string,
            vol.Optional(CONF_NODE_ICON): cv.icon,
            vol.Optional(CONF_NODE_MAX_VALUE): vol.Coerce(float),
            vol.Optional(CONF_NODE_MIN_VALUE): vol.Coerce(float),
            vol.Optional(CONF_NODE_STEP): vol.Coerce(float),
            vol.Optional(CONF_NODE_UNIQUE_ID): cv.string,
            vol.Optional(CONF_NODE_UNIT_OF_MEASUREMENT): cv.string,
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
    """Set up asyncua numbers from YAML platform config."""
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
    """Set up asyncua numbers from a config entry."""
    nodes: list[dict[str, Any]] = []
    for section in entry.data.get(CONF_NUMBERS, []):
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
    """Set up asyncua number entities from node configs."""
    coordinator_nodes: dict[str, list[dict[str, Any]]] = {}
    coordinators: dict[str, AsyncuaCoordinator] = {}
    asyncua_numbers: list = []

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
            asyncua_numbers.append(
                AsyncuaNumber(
                    coordinator=coordinators[key_coordinator],
                    name=val_sensor[CONF_NODE_NAME],
                    unique_id=val_sensor.get(CONF_NODE_UNIQUE_ID),
                    hub=val_sensor[CONF_NODE_HUB],
                    node_id=val_sensor[CONF_NODE_ID],
                    device_class=val_sensor.get(CONF_NODE_DEVICE_CLASS),
                    device_identifier=val_sensor.get(CONF_NODE_DEVICE_IDENTIFIER),
                    device_manufacturer=val_sensor.get(CONF_NODE_DEVICE_MANUFACTURER),
                    device_model=val_sensor.get(CONF_NODE_DEVICE_MODEL),
                    device_name=val_sensor.get(CONF_NODE_DEVICE_NAME),
                    icon=val_sensor.get(CONF_NODE_ICON),
                    max_value=val_sensor.get(CONF_NODE_MAX_VALUE),
                    min_value=val_sensor.get(CONF_NODE_MIN_VALUE),
                    step=val_sensor.get(CONF_NODE_STEP),
                    unit_of_measurement=val_sensor.get(CONF_NODE_UNIT_OF_MEASUREMENT),
                )
            )
    async_add_entities(new_entities=asyncua_numbers)


class AsyncuaNumber(AsyncuaEntity, NumberEntity):
    """A number implementation for writable Asyncua OPCUA nodes."""

    def __init__(
        self,
        coordinator: AsyncuaCoordinator,
        name: str,
        hub: str,
        node_id: str,
        device_class: str | None = None,
        device_identifier: str | None = None,
        device_manufacturer: str | None = None,
        device_model: str | None = None,
        device_name: str | None = None,
        icon: str | None = None,
        max_value: float | None = None,
        min_value: float | None = None,
        step: float | None = None,
        unique_id: str | None = None,
        unit_of_measurement: str | None = None,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator=coordinator)
        self._attr_name = name
        self._attr_unique_id = (
            unique_id if unique_id is not None else f"{DOMAIN}.{hub}.{node_id}"
        )
        self._attr_device_class = device_class
        self._attr_icon = icon
        self._attr_mode = NumberMode.BOX
        if device_identifier is not None:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, device_identifier)},
                manufacturer=device_manufacturer,
                model=device_model,
                name=device_name if device_name is not None else device_identifier,
            )
        if max_value is not None:
            self._attr_native_max_value = max_value
        if min_value is not None:
            self._attr_native_min_value = min_value
        if step is not None:
            self._attr_native_step = step
        self._attr_native_unit_of_measurement = unit_of_measurement
        self._attr_suggested_display_precision = ANALOG_DECIMAL_PLACES
        self._attr_native_value = self._parse_coordinator_data(coordinator.data)
        self._node_id = node_id

    def _parse_coordinator_data(self, coordinator_data: dict[str, Any]) -> float | None:
        """Parse the value from the mapped coordinator."""
        if coordinator_data is None:
            return None
        value = coordinator_data.get(self._attr_name)
        return round(float(value), ANALOG_DECIMAL_PLACES) if value is not None else None

    async def async_set_native_value(self, value: float) -> None:
        """Set the number value."""
        value = round(float(value), ANALOG_DECIMAL_PLACES)
        await self.coordinator.hub.set_value(
            nodeid=self._node_id,
            value=value,
        )
        self._attr_native_value = value
        await self.coordinator.async_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle update of the data."""
        self._attr_native_value = self._parse_coordinator_data(
            coordinator_data=self.coordinator.data,
        )
        self.async_write_ha_state()
