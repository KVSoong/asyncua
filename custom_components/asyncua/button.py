"""Platform for button integration."""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.components.button import ButtonEntity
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
    CONF_BUTTONS,
    CONF_NODE_DEVICE_IDENTIFIER,
    CONF_NODE_DEVICE_MANUFACTURER,
    CONF_NODE_DEVICE_MODEL,
    CONF_NODE_DEVICE_NAME,
    CONF_NODE_HUB,
    CONF_NODE_ICON,
    CONF_NODE_ID,
    CONF_NODE_NAME,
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
    """Set up asyncua buttons from YAML platform config."""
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
    """Set up asyncua buttons from a config entry."""
    nodes: list[dict[str, str]] = []
    for section in entry.data.get(CONF_BUTTONS, []):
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
    """Set up asyncua button entities from node configs."""
    asyncua_buttons: list = []

    for _idx_node, val_node in enumerate(nodes):
        hub_name = val_node[CONF_NODE_HUB]
        if hub_name not in hass.data[DOMAIN]:
            raise ConfigEntryError(
                f"Asyncua hub {hub_name} not found. Specify a valid asyncua hub in the configuration."
            )
        asyncua_buttons.append(
            AsyncuaButton(
                coordinator=hass.data[DOMAIN][hub_name],
                name=val_node[CONF_NODE_NAME],
                unique_id=val_node.get(CONF_NODE_UNIQUE_ID),
                hub=hub_name,
                node_id=val_node[CONF_NODE_ID],
                device_identifier=val_node.get(CONF_NODE_DEVICE_IDENTIFIER),
                device_manufacturer=val_node.get(CONF_NODE_DEVICE_MANUFACTURER),
                device_model=val_node.get(CONF_NODE_DEVICE_MODEL),
                device_name=val_node.get(CONF_NODE_DEVICE_NAME),
                icon=val_node.get(CONF_NODE_ICON),
            )
        )
    async_add_entities(new_entities=asyncua_buttons)


class AsyncuaButton(AsyncuaEntity, ButtonEntity):
    """A button implementation for writable Asyncua OPCUA nodes."""

    def __init__(
        self,
        coordinator: AsyncuaCoordinator,
        name: str,
        hub: str,
        node_id: str,
        unique_id: str | None = None,
        device_identifier: str | None = None,
        device_manufacturer: str | None = None,
        device_model: str | None = None,
        device_name: str | None = None,
        icon: str | None = None,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator=coordinator)
        self._coordinator = coordinator
        self._attr_name = name
        self._attr_unique_id = (
            unique_id if unique_id is not None else f"{DOMAIN}.{hub}.{node_id}"
        )
        if device_identifier is not None:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, device_identifier)},
                manufacturer=device_manufacturer,
                model=device_model,
                name=device_name if device_name is not None else device_identifier,
            )
        self._attr_icon = icon
        self._node_id = node_id

    @property
    def available(self) -> bool:
        """Return True while the hub is connected."""
        return self.coordinator.hub.connected

    async def async_press(self) -> None:
        """Handle the button press."""
        await self._coordinator.hub.set_value(
            nodeid=self._node_id,
            value=True,
        )
        await self._coordinator.async_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle update of the data."""
        self.async_write_ha_state()
