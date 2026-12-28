"""Platform for sensor integration."""
from __future__ import annotations

import logging
import math
from typing import Any, Union

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.components.sensor.const import NON_NUMERIC_DEVICE_CLASSES
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import (
    ConfigType,
    DiscoveryInfoType,
)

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
    CONF_NODE_NAME,
    CONF_NODE_OPTIONS,
    CONF_NODE_STATE_CLASS,
    CONF_NODE_UNIQUE_ID,
    CONF_NODE_REPLACES,
    CONF_NODE_UNIT_OF_MEASUREMENT,
    CONF_NODE_VALUE_MAP,
    CONF_NODES,
    CONF_SENSORS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STATE_CLASS_NONE = "none"


def _is_numeric(value: Any) -> bool:
    """Return True for numbers and for texts that contain a number."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


NODE_SCHEMA = {
    CONF_NODES: [
        {
            vol.Optional(CONF_NODE_DEVICE_CLASS): cv.string,
            vol.Optional(CONF_NODE_DEVICE_IDENTIFIER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MANUFACTURER): cv.string,
            vol.Optional(CONF_NODE_DEVICE_MODEL): cv.string,
            vol.Optional(CONF_NODE_DEVICE_NAME): cv.string,
            vol.Optional(CONF_NODE_ICON): cv.icon,
            vol.Optional(CONF_NODE_OPTIONS): vol.All(cv.ensure_list, [cv.string]),
            vol.Optional(CONF_NODE_STATE_CLASS): cv.string,
            vol.Optional(CONF_NODE_UNIT_OF_MEASUREMENT): cv.string,
            vol.Optional(CONF_NODE_UNIQUE_ID): cv.string,
            vol.Optional(CONF_NODE_REPLACES): cv.entity_id,
            vol.Optional(CONF_NODE_VALUE_MAP): {cv.string: cv.string},
            vol.Required(CONF_NODE_ID): cv.string,
            vol.Required(CONF_NODE_NAME): cv.string,
            vol.Required(CONF_NODE_HUB): cv.string,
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
    """Set up asyncua_sensor coordinator_nodes."""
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
    """Set up asyncua sensors from a config entry."""
    nodes: list[dict[str, str]] = []
    for section in entry.data.get(CONF_SENSORS, []):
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
    """Set up asyncua sensor entities from node configs."""
    coordinator_nodes: dict[str, list[dict[str, str]]] = {}
    coordinators: dict[str, AsyncuaCoordinator] = {}
    asyncua_sensors: list = []

    # Compile dictionary of {hub: [node0, node1, ...]}
    for _idx_node, val_node in enumerate(nodes):
        if val_node[CONF_NODE_HUB] not in coordinator_nodes.keys():
            coordinator_nodes[val_node[CONF_NODE_HUB]] = []
        coordinator_nodes[val_node[CONF_NODE_HUB]].append(val_node)

    for key_coordinator, val_coordinator in coordinator_nodes.items():
        # Get the respective asyncua coordinator
        if key_coordinator not in hass.data[DOMAIN].keys():
            raise ConfigEntryError(
                f"Asyncua hub {key_coordinator} not found. Specify a valid asyncua hub in the configuration."
            )
        coordinators[key_coordinator] = hass.data[DOMAIN][key_coordinator]
        coordinators[key_coordinator].add_sensors(sensors=val_coordinator)
        hass.async_create_task(coordinators[key_coordinator].async_request_refresh())

        # Create sensors with injecting respective asyncua coordinator
        for _idx_sensor, val_sensor in enumerate(val_coordinator):
            asyncua_sensors.append(
                AsyncuaSensor(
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
                    options=val_sensor.get(CONF_NODE_OPTIONS),
                    state_class=val_sensor.get(CONF_NODE_STATE_CLASS),
                    unit_of_measurement=val_sensor.get(CONF_NODE_UNIT_OF_MEASUREMENT),
                    value_map=val_sensor.get(CONF_NODE_VALUE_MAP),
                )
            )
    async_add_entities(new_entities=asyncua_sensors)


class AsyncuaSensor(AsyncuaEntity, SensorEntity):
    """A sensor implementation for Asyncua OPCUA nodes."""

    def __init__(
        self,
        coordinator: AsyncuaCoordinator,
        name: str,
        hub: str,
        node_id: str,
        device_class: Any,
        device_identifier: str | None = None,
        device_manufacturer: str | None = None,
        device_model: str | None = None,
        device_name: str | None = None,
        icon: str | None = None,
        options: list[str] | None = None,
        unique_id: Union[str, None] = None,
        state_class: str | None = None,
        precision: int = ANALOG_DECIMAL_PLACES,
        unit_of_measurement: Union[str, None] = None,
        value_map: dict[str, str] | None = None,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator=coordinator)
        self._attr_name = name
        self._attr_unique_id = (
            unique_id if unique_id is not None else f"{DOMAIN}.{hub}.{node_id}"
        )
        self._attr_device_class = device_class
        self._attr_icon = icon
        if device_identifier is not None:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, device_identifier)},
                manufacturer=device_manufacturer,
                model=device_model,
                name=device_name if device_name is not None else device_identifier,
            )
        self._attr_native_unit_of_measurement = unit_of_measurement
        self._value_map = value_map
        self._configured_state_class = state_class
        # Texts never get the default state class, see state_class.
        self._is_text = (
            options is not None
            or value_map is not None
            or device_class in NON_NUMERIC_DEVICE_CLASSES
        )
        self._attr_native_value = self._parse_coordinator_data(
            coordinator_data=coordinator.data
        )
        if options is not None:
            self._attr_options = options
        self._attr_suggested_display_precision = precision
        # self._attr_unit_of_measurement = unit_of_measurement
        self._hub = hub
        self._node_id = node_id

    @property
    def state_class(self) -> str | None:
        """Return the configured state class, by default measurement.

        Without state_class in YAML a sensor is a measurement until its node
        returns something that is not a number. "none" turns the default off.
        """
        if self._configured_state_class is not None:
            if self._configured_state_class == STATE_CLASS_NONE:
                return None
            return self._configured_state_class
        return None if self._is_text else SensorStateClass.MEASUREMENT

    @property
    def suggested_display_precision(self) -> int | None:
        """Return no precision for text values.

        A precision marks the sensor as numeric for Home Assistant, which then
        rejects string values (e.g. firmware version) as non-numeric.
        """
        if isinstance(self.native_value, str):
            return None
        return self._attr_suggested_display_precision

    @property
    def unique_id(self) -> str | None:
        """Return the unique_id of the sensor."""
        return self._attr_unique_id

    @property
    def node_id(self) -> str:
        """Return the node address provided by the OPCUA server."""
        return self._node_id

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose the OPC UA status name when the server reports a bad value."""
        status = self.coordinator.hub.status_codes.get(self._attr_name)
        return {"opcua_status": status} if status else None

    def _parse_coordinator_data(
        self,
        coordinator_data: dict[str, Any],
    ) -> Any:
        """Parse the value from the mapped coordinator."""
        if coordinator_data is None:
            return None
        if self._attr_name is None:
            raise ConfigEntryError(
                f"Unable to find {self._attr_name} in coordinator {self.coordinator.name}"
            )
        value = coordinator_data.get(self._attr_name)
        if self._value_map is not None:
            value = self._value_map.get(str(value), value)
        if value is not None and not _is_numeric(value):
            self._is_text = True
        if isinstance(value, float):
            if not math.isfinite(value):
                # Home Assistant rejects NaN and infinity with an exception,
                # which would also stop the update of the other entities.
                return None
            return round(value, ANALOG_DECIMAL_PLACES)
        return value

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle update of the data."""
        self._attr_native_value = self._parse_coordinator_data(
            coordinator_data=self.coordinator.data,
        )
        self.async_write_ha_state()
