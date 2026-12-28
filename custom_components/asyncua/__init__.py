"""The asyncua integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import functools
import logging
import time
from typing import Any

from asyncua import Client, ua
from asyncua.common import ua_utils
from asyncua.ua.uatypes import DataValue
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, SOURCE_IMPORT
from homeassistant.const import ATTR_ENTITY_ID, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback, split_entity_id
from homeassistant.exceptions import (
    ConfigEntryError,
    ServiceValidationError,
)
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import DEFAULT_SCAN_INTERVAL
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .client import SerializedClient
from .subscription import SubscriptionCache

from .const import (
    ANALOG_DECIMAL_PLACES,
    ATTR_NODE_HUB,
    ATTR_NODE_ID,
    ATTR_VALUE,
    CONF_BINARY_SENSORS,
    CONF_BUTTONS,
    CONF_HUB_ID,
    CONF_HUB_MANUFACTURER,
    CONF_HUB_MODEL,
    CONF_HUB_PASSWORD,
    CONF_HUB_RECONNECT_INTERVAL,
    CONF_HUB_SCAN_INTERVAL,
    CONF_HUB_TIMEOUT,
    CONF_HUB_SECURITY,
    CONF_HUB_URL,
    CONF_HUB_USERNAME,
    CONF_NUMBERS,
    CONF_NODE_ID,
    CONF_NODE_NAME,
    CONF_NODE_REPLACES,
    CONF_NODE_UNIQUE_ID,
    CONF_NODES,
    CONF_SENSORS,
    CONF_SELECTS,
    CONF_SECURITY_APPLICATION_URI,
    CONF_SECURITY_CERTIFICATE,
    CONF_SECURITY_CERTIFICATE_USER_TOKEN,
    CONF_SECURITY_CRLS,
    CONF_SECURITY_MODE,
    CONF_SECURITY_POLICY,
    CONF_SECURITY_PRIVATE_KEY,
    CONF_SECURITY_PRIVATE_KEY_PASSWORD,
    CONF_SECURITY_TRUSTED_CERTIFICATES,
    CONF_SECURITY_VERIFY_HOSTNAME,
    CONF_SWITCHES,
    DEFAULT_HUB_SCAN_INTERVAL,
    DOMAIN,
    RECONNECT_MAX_DELAY,
    SERVICE_SET_VALUE,
)
from .security import SECURITY_MODES, SECURITY_POLICIES, HubSecurity

_LOGGER = logging.getLogger("asyncua")
_LOGGER.setLevel(logging.WARNING)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.NUMBER,
]

SECURITY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SECURITY_POLICY): vol.In(SECURITY_POLICIES),
        vol.Optional(CONF_SECURITY_MODE, default="SignAndEncrypt"): vol.In(
            list(SECURITY_MODES)
        ),
        vol.Required(CONF_SECURITY_CERTIFICATE): cv.string,
        vol.Required(CONF_SECURITY_PRIVATE_KEY): cv.string,
        vol.Optional(CONF_SECURITY_PRIVATE_KEY_PASSWORD): cv.string,
        vol.Optional(CONF_SECURITY_APPLICATION_URI): cv.string,
        vol.Optional(CONF_SECURITY_TRUSTED_CERTIFICATES, default=[]): vol.All(
            cv.ensure_list, [cv.string]
        ),
        vol.Optional(CONF_SECURITY_CRLS, default=[]): vol.All(
            cv.ensure_list, [cv.string]
        ),
        vol.Optional(CONF_SECURITY_VERIFY_HOSTNAME, default=True): cv.boolean,
        vol.Optional(CONF_SECURITY_CERTIFICATE_USER_TOKEN, default=False): cv.boolean,
    }
)

BASE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HUB_ID): cv.string,
        vol.Required(CONF_HUB_URL): cv.string,
        vol.Optional(CONF_HUB_MANUFACTURER, default=""): cv.string,
        vol.Optional(CONF_HUB_MODEL, default=""): cv.string,
        vol.Optional(
            CONF_HUB_SCAN_INTERVAL, default=DEFAULT_HUB_SCAN_INTERVAL
        ): cv.positive_int,
        vol.Optional("serialize_requests", default=False): cv.boolean,
        vol.Optional("subscription", default=False): cv.boolean,
        vol.Optional("publishing_interval", default=1000): vol.All(
            vol.Coerce(float), vol.Range(min=100)
        ),
        vol.Optional("session_name"): cv.string,
        vol.Optional(CONF_HUB_TIMEOUT, default=10): vol.All(
            vol.Coerce(float), vol.Range(min=0, min_included=False)
        ),
        vol.Inclusive(CONF_HUB_USERNAME, None): cv.string,
        vol.Inclusive(CONF_HUB_PASSWORD, None): cv.string,
        vol.Optional(CONF_HUB_SECURITY): SECURITY_SCHEMA,
        # Seconds to wait before the first reconnect attempt after a failed
        # connect; doubles on every further failure (max 300 s). 0 = no wait.
        vol.Optional(CONF_HUB_RECONNECT_INTERVAL, default=0): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=RECONNECT_MAX_DELAY)
        ),
        vol.Optional(CONF_SENSORS, default=[]): cv.ensure_list,
        vol.Optional(CONF_BINARY_SENSORS, default=[]): cv.ensure_list,
        vol.Optional(CONF_SWITCHES, default=[]): cv.ensure_list,
        vol.Optional(CONF_SELECTS, default=[]): cv.ensure_list,
        vol.Optional(CONF_BUTTONS, default=[]): cv.ensure_list,
        vol.Optional(CONF_NUMBERS, default=[]): cv.ensure_list,
    }
)

def _validate_set_value_service(data: dict[str, Any]) -> dict[str, Any]:
    """Require either entity targets or a legacy hub/node pair."""
    has_entities = bool(data.get(ATTR_ENTITY_ID))
    has_hub = ATTR_NODE_HUB in data
    has_node = ATTR_NODE_ID in data
    if has_entities and (has_hub or has_node):
        raise vol.Invalid("Use either entity_id or hub/nodeid, not both")
    if not has_entities and not (has_hub and has_node):
        raise vol.Invalid("entity_id or both hub and nodeid are required")
    if has_hub != has_node:
        raise vol.Invalid("hub and nodeid must be supplied together")
    return data


SERVICE_SET_VALUE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional(ATTR_ENTITY_ID): cv.entity_ids,
            vol.Optional(ATTR_NODE_HUB): cv.string,
            vol.Optional(ATTR_NODE_ID): cv.string,
            vol.Required(ATTR_VALUE): vol.Any(
                float,
                int,
                str,
                cv.byte,
                cv.boolean,
                cv.time,
            ),
        }
    ),
    _validate_set_value_service,
)


def _configured_entity_targets(config: ConfigType) -> dict[str, tuple[str, str]]:
    """Map asyncua entity unique IDs to their configured hub and OPC node."""
    targets: dict[str, tuple[str, str]] = {}
    for hub_config in config.get(DOMAIN, []):
        hub_name = hub_config[CONF_HUB_ID]
        for platform in (
            CONF_SWITCHES,
            CONF_SELECTS,
            CONF_BUTTONS,
            CONF_NUMBERS,
        ):
            for section in hub_config.get(platform, []):
                for node in section.get(CONF_NODES, []):
                    node_id = node[CONF_NODE_ID]
                    unique_id = node.get(
                        CONF_NODE_UNIQUE_ID,
                        f"{DOMAIN}.{hub_name}.{node_id}",
                    )
                    targets[unique_id] = (hub_name, node_id)
    return targets

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.All(
            cv.ensure_list,
            [
                vol.Any(BASE_SCHEMA),
            ],
        ),
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(
    hass: HomeAssistant,
    config: ConfigType,
) -> bool:
    """Set up asyncua from YAML by importing hubs as config entries."""
    hass.data[DOMAIN] = {}
    entity_targets = _configured_entity_targets(config)

    async def _set_value(service):
        targets: list[tuple[str, str]] = []
        entity_ids = service.data.get(ATTR_ENTITY_ID)
        if entity_ids:
            registry = er.async_get(hass)
            for entity_id in entity_ids:
                registry_entry = registry.async_get(entity_id)
                target = (
                    entity_targets.get(registry_entry.unique_id)
                    if registry_entry is not None
                    else None
                )
                if target is None:
                    raise ServiceValidationError(
                        f"No configured asyncua node found for entity {entity_id}"
                    )
                targets.append(target)
        else:
            targets.append(
                (service.data[ATTR_NODE_HUB], service.data[ATTR_NODE_ID])
            )

        refresh_hubs: set[str] = set()
        for hub_name, node_id in targets:
            coordinator = hass.data[DOMAIN].get(hub_name)
            if coordinator is None:
                raise ServiceValidationError(f"Asyncua hub {hub_name} not found")
            await coordinator.hub.set_value(
                nodeid=node_id,
                value=service.data[ATTR_VALUE],
            )
            refresh_hubs.add(hub_name)
        for hub_name in refresh_hubs:
            await hass.data[DOMAIN][hub_name].async_request_refresh()
        return True

    if not hass.services.has_service(DOMAIN, SERVICE_SET_VALUE):
        hass.services.async_register(
            domain=DOMAIN,
            service=f"{SERVICE_SET_VALUE}",
            service_func=_set_value,
            schema=SERVICE_SET_VALUE_SCHEMA,
        )

    # The import flows must not be awaited here: creating a new config entry
    # sets it up, which waits for this integration's setup to finish, so
    # awaiting them deadlocks the whole integration (e.g. a hub added to YAML).
    # Keep current YAML connection options even when an existing entry is stale.
    hass.data[f"{DOMAIN}_yaml_hubs"] = {
        hub[CONF_HUB_ID]: hub for hub in config.get(DOMAIN, [])
    }
    for hub in config.get(DOMAIN, []):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_IMPORT},
                data=hub,
            ),
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up an asyncua config entry."""
    hub_config = entry.data
    hub_name = hub_config[CONF_HUB_ID]
    connection_config = hass.data.get(f"{DOMAIN}_yaml_hubs", {}).get(
        hub_name, hub_config
    )

    if hub_name in hass.data[DOMAIN]:
        raise ConfigEntryError(
            f"Duplicated hub detected {hub_name}. OPCUA hub name must be unique."
        )

    hass.data[DOMAIN][hub_name] = AsyncuaCoordinator(
        hass=hass,
        name=hub_name,
        hub=OpcuaHub(
            hub_name=hub_name,
            hub_manufacturer=hub_config[CONF_HUB_MANUFACTURER],
            hub_model=hub_config[CONF_HUB_MODEL],
            hub_url=hub_config[CONF_HUB_URL],
            timeout=connection_config.get(CONF_HUB_TIMEOUT, 10),
            serialize_requests=connection_config.get("serialize_requests", False),
            subscription=connection_config.get("subscription", False),
            publishing_interval=connection_config.get("publishing_interval", 1000),
            session_name=connection_config.get("session_name"),
            username=hub_config.get(CONF_HUB_USERNAME),
            password=hub_config.get(CONF_HUB_PASSWORD),
            security=_hub_security(hub_config.get(CONF_HUB_SECURITY)),
            reconnect_interval=connection_config.get(CONF_HUB_RECONNECT_INTERVAL, 0),
        ),
        update_interval_in_second=timedelta(
            seconds=hub_config.get(CONF_HUB_SCAN_INTERVAL, DEFAULT_HUB_SCAN_INTERVAL),
        ),
    )
    coordinator = hass.data[DOMAIN][hub_name]

    async def _async_close_on_stop(_event: Event) -> None:
        """Close the session on shutdown so the server frees its session slot.

        Config entries are not unloaded when Home Assistant stops, and servers
        with few session slots (e.g. embedded devices) would otherwise reject
        the next connection until the abandoned session times out.
        """
        await coordinator.hub.async_disconnect()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close_on_stop)
    )
    _async_adopt_replaced_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


_PLATFORM_SECTIONS: dict[str, Platform] = {
    CONF_SENSORS: Platform.SENSOR,
    CONF_BINARY_SENSORS: Platform.BINARY_SENSOR,
    CONF_SWITCHES: Platform.SWITCH,
    CONF_NUMBERS: Platform.NUMBER,
    CONF_SELECTS: Platform.SELECT,
    CONF_BUTTONS: Platform.BUTTON,
}


@callback
def _async_adopt_replaced_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Let nodes take over the entity_id of an entity they replace.

    A node with ``replaces: sensor.old_entity`` (and a ``unique_id``) gets the
    entity_id of an entity from another integration, e.g. after moving a
    device from Modbus to OPC UA. The old registry entry is removed only if
    nothing provides it any more, so the history and long-term statistics
    (keyed by entity_id) continue without manual steps.
    """
    registry = er.async_get(hass)
    for section_key, platform in _PLATFORM_SECTIONS.items():
        for section in entry.data.get(section_key, []):
            for node in section.get(CONF_NODES, []):
                old_entity_id = node.get(CONF_NODE_REPLACES)
                unique_id = node.get(CONF_NODE_UNIQUE_ID)
                if not old_entity_id:
                    continue
                if not unique_id or split_entity_id(old_entity_id)[0] != platform:
                    _LOGGER.warning(
                        "Ignoring replaces: %s for node %s (needs a unique_id and "
                        "the same entity domain)",
                        old_entity_id,
                        node.get(CONF_NODE_NAME),
                    )
                    continue
                if registry.async_get_entity_id(platform, DOMAIN, unique_id):
                    continue  # already adopted earlier
                old_entry = registry.async_get(old_entity_id)
                if old_entry is not None:
                    state = hass.states.get(old_entity_id)
                    if old_entry.platform == DOMAIN or (
                        state is not None and not state.attributes.get("restored")
                    ):
                        _LOGGER.warning(
                            "Not replacing %s: it is still provided by %s",
                            old_entity_id,
                            old_entry.platform,
                        )
                        continue
                    registry.async_remove(old_entity_id)
                registry.async_get_or_create(
                    platform,
                    DOMAIN,
                    unique_id,
                    suggested_object_id=split_entity_id(old_entity_id)[1],
                    config_entry=entry,
                )
                _LOGGER.info("%s now provided by asyncua node %s", old_entity_id, unique_id)


def _hub_security(config: dict[str, Any] | None) -> HubSecurity | None:
    """Build the security settings of a hub from its YAML configuration."""
    if not config:
        return None
    return HubSecurity(
        policy=config[CONF_SECURITY_POLICY],
        mode=config.get(CONF_SECURITY_MODE, "SignAndEncrypt"),
        certificate=config[CONF_SECURITY_CERTIFICATE],
        private_key=config[CONF_SECURITY_PRIVATE_KEY],
        private_key_password=config.get(CONF_SECURITY_PRIVATE_KEY_PASSWORD),
        application_uri=config.get(CONF_SECURITY_APPLICATION_URI),
        trusted_certificates=list(config.get(CONF_SECURITY_TRUSTED_CERTIFICATES, [])),
        certificate_revocation_lists=list(config.get(CONF_SECURITY_CRLS, [])),
        verify_hostname=config.get(CONF_SECURITY_VERIFY_HOSTNAME, True),
        certificate_user_token=config.get(CONF_SECURITY_CERTIFICATE_USER_TOKEN, False),
    )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an asyncua config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator = hass.data[DOMAIN].pop(entry.data[CONF_HUB_ID], None)
        if coordinator is not None:
            await coordinator.hub.async_disconnect()
    return unload_ok


_INTEGER_VARIANT_TYPES = (
    ua.VariantType.SByte,
    ua.VariantType.Byte,
    ua.VariantType.Int16,
    ua.VariantType.UInt16,
    ua.VariantType.Int32,
    ua.VariantType.UInt32,
    ua.VariantType.Int64,
    ua.VariantType.UInt64,
)


class InvalidWriteValue(ValueError):
    """The value cannot be converted to the node's data type."""


class ReconnectPending(ConnectionError):
    """A reconnect attempt is not due yet (backoff)."""


class OpcuaHub:
    """Hub that coordinate communicate to OPCUA server."""

    def __init__(
        self,
        hub_name: str,
        hub_manufacturer: str,
        hub_model: str,
        hub_url: str,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10,
        serialize_requests: bool = False,
        subscription: bool = False,
        publishing_interval: float = 1000,
        session_name: str | None = None,
        security: HubSecurity | None = None,
        reconnect_interval: float = 0,
    ) -> None:
        """Initialize the OPCUA hub."""
        self._hub_name = hub_name
        self._hub_url = hub_url
        self._username = username
        self._password = password
        self._security = security
        self._reconnect_interval = reconnect_interval
        self._retry_delay = 0.0
        self._retry_at: float | None = None
        self._namespaces: list[str] = []
        self.status_codes: dict[str, str] = {}
        self._subscription_enabled = subscription
        self._publishing_interval = publishing_interval
        self._session_name = session_name or f"Home Assistant - {hub_name}"
        self._subscription_cache = None
        self._serialize_requests = serialize_requests
        self._timeout = timeout
        _LOGGER.debug(
            "OPC UA hub %s: request/connect timeout %.1f s, reconnect base %.1f s",
            hub_name, timeout, reconnect_interval,
        )
        self._read_chunk_size = 8
        self._connected: bool = False
        self.device_info = DeviceInfo(
            configuration_url=hub_url,
            manufacturer=hub_manufacturer,
            model=hub_model,
        )

        """Asyncua client"""
        self.client: Client = self._create_client()

        self._request_lock = asyncio.Lock()
        self.packet_count: int = 0
        self.elapsed_time: float = 0
        self.cache_val: dict[str, Any] = {}

    def _create_client(self) -> Client:
        """Create and configure an asyncua client instance."""
        client_class = SerializedClient if self._serialize_requests else Client
        client = client_class(
            url=self._hub_url,
            timeout=self._timeout,
        )
        # A distinct session name makes PLC diagnostics attributable to a hub.
        client.name = self._session_name
        client.description = self._session_name

        async def connection_lost(error: Exception) -> None:
            # The library supervisor reports the original health-check failure
            # before later reads only see "client is disconnected".
            _LOGGER.error(
                "OPC UA connection lost for %s: %s: %r",
                self._hub_name, type(error).__name__, error,
                exc_info=(type(error), error, error.__traceback__),
            )

        client.connection_lost_callback = connection_lost
        client.secure_channel_timeout = 60000  # 1 minute
        client.session_timeout = 60000  # Respect the PLC's observed session limit.

        if self._username is not None:
            client.set_user(username=self._username)
        if self._password is not None:
            client.set_password(pwd=self._password)
        return client

    async def _async_ensure_connected(self) -> None:
        """Connect to the OPC UA server if the persistent session is down."""
        if self.connected:
            return
        if self._retry_at is not None and time.monotonic() < self._retry_at:
            raise ReconnectPending(
                f"Waiting {self._retry_at - time.monotonic():.0f} s before reconnecting"
            )
        try:
            if self._security is not None:
                # Files are read on every reconnect, so renewed certificates and
                # CRLs are used without a restart.
                await asyncio.wait_for(
                    self._security.async_apply(self.client, self._hub_url),
                    timeout=self._timeout,
                )
            await asyncio.wait_for(self.client.connect(), timeout=self._timeout)
            self._namespaces = await self.client.get_namespace_array()
        except Exception:
            self._schedule_retry()
            raise
        self._retry_at = None
        self._retry_delay = 0.0
        self.connected = True
        if (
            not isinstance(self.client, SerializedClient)
            and self.client.session_timeout / 2000 < self._timeout
        ):
            _LOGGER.warning(
                "OPC UA %s: server revised session timeout to %.1f s; "
                "health probe remains capped at %.1f s below request timeout %.1f s",
                self._hub_name, self.client.session_timeout / 1000,
                self.client.session_timeout / 2000, self._timeout,
            )
        _LOGGER.info(
            "OPC UA connected for %s: revised channel lifetime %.1f s, "
            "session timeout %.1f s, request timeout %.1f s",
            self._hub_name, self.client.secure_channel_timeout / 1000,
            self.client.session_timeout / 1000, self._timeout,
        )

    def _schedule_retry(self) -> None:
        """Back off reconnect attempts (doubling, up to RECONNECT_MAX_DELAY)."""
        if not self._reconnect_interval:
            return
        self._retry_delay = min(
            max(self._retry_delay * 2, self._reconnect_interval), RECONNECT_MAX_DELAY
        )
        self._retry_at = time.monotonic() + self._retry_delay

    def _node(self, nodeid: str):
        """Return a node; ``nsu=<namespace uri>;...`` is resolved to its index."""
        if nodeid.startswith("nsu="):
            uri, _sep, rest = nodeid[4:].partition(";")
            try:
                index = self._namespaces.index(uri)
            except ValueError as err:
                raise ua.UaError(
                    f"Namespace {uri} not found on {self.hub_url}"
                ) from err
            nodeid = f"ns={index};{rest}"
        return self.client.get_node(nodeid)

    async def async_disconnect(self) -> None:
        """Disconnect the OPC UA client and mark the hub offline."""
        try:
            # Bounded, so an unreachable server cannot hold up shutdown.
            cache, self._subscription_cache = self._subscription_cache, None
            async def close_client():
                try:
                    if cache is not None:
                        await cache.close()
                finally:
                    await self.client.disconnect()
            await asyncio.wait_for(close_client(), timeout=min(self._timeout, 10))
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Ignoring OPC UA disconnect error for %s @ %s: %s",
                self.hub_name,
                self.hub_url,
                err,
            )
        finally:
            self.connected = False
            self.cache_val.clear()
            self.status_codes.clear()
            # Always release the transport, including cancellation/failed handshake.
            self.client.disconnect_socket()

    async def _async_reset_connection(self) -> None:
        """Close the current session and create a clean client for reconnect."""
        await self.async_disconnect()
        self.client = self._create_client()

    @property
    def hub_name(self) -> str:
        """Return opcua hub name."""
        return self._hub_name

    @property
    def hub_url(self) -> str:
        """Return opcua hub url."""
        return self._hub_url

    @property
    def connected(self) -> bool:
        """Return connection status."""
        return self._connected

    @connected.setter
    def connected(self, val: bool) -> None:
        """Set connection status."""
        self._connected = val

    @staticmethod
    def asyncua_wrapper(
        func: Callable[..., Any],
    ) -> Callable[..., Any]:
        """Wrap function to manage OPCUA transaction."""

        @functools.wraps(func)
        async def get_set_wrapper(self, *args: Any, **kwargs: Any) -> Any:
            data = {}
            async with self._request_lock:
                try:
                    start_time = time.perf_counter()
                    await self._async_ensure_connected()
                    data = await func(self, *args, **kwargs)
                    self.packet_count += 1
                    self.elapsed_time = time.perf_counter() - start_time
                    self.connected = True
                except asyncio.CancelledError:
                    # HA may cancel an update during unload/shutdown. Do not leave
                    # its partially established transport alive or swallow cancellation.
                    await self._async_reset_connection()
                    raise
                except ReconnectPending as err:
                    _LOGGER.debug("%s @ %s: %s", self.hub_name, self.hub_url, err)
                except InvalidWriteValue as err:
                    # A bad value is a caller error, not a connection problem.
                    _LOGGER.error("OPC UA write rejected for %s: %s", self.hub_name, err)
                except (
                    RuntimeError,
                    TimeoutError,
                    ConnectionRefusedError,
                    ConnectionError,
                    OSError,
                    Exception,
                ) as e:
                    _LOGGER.error(
                        "OPC UA request failed for %s @ %s, resetting connection: %s: %r",
                        self.hub_name,
                        self.hub_url,
                        type(e).__name__,
                        e,
                        exc_info=True,
                    )
                    if self.connected:
                        self._schedule_retry()
                    await self._async_reset_connection()
            return data

        return get_set_wrapper

    @asyncua_wrapper
    async def get_value(self, nodeid: str) -> Any:
        """Get node value and return value."""
        if isinstance(self.client, SerializedClient):
            async with self.client.service_lock:
                value = await self._node(nodeid).read_value()
                self.client.service_completed()
                return value
        return await self._node(nodeid).read_value()

    def _store(self, data: dict[str, Any], key: str, data_value: ua.DataValue) -> None:
        """Store a read result.

        A value with a bad StatusCode (e.g. BadSensorFailure) is stored as None,
        so its entity stays available with an unknown state. An uncertain value
        (e.g. UncertainLastUsableValue) is kept. For both, the status name is
        kept in ``status_codes``. Lost connections make the entities unavailable.
        """
        status = data_value.StatusCode
        # The two high bits of a StatusCode: 00 Good, 01 Uncertain, 10 Bad.
        severity = 0 if status is None else status.value >> 30
        if severity == 0b10:
            data[key] = None
        else:
            data[key] = data_value.Value.Value if data_value.Value is not None else None
        if severity == 0:
            self.status_codes.pop(key, None)
        else:
            self.status_codes[key] = status.name

    @asyncua_wrapper
    async def get_values(self, node_key_pair: dict[str, str]) -> dict | None:
        """Get multiple node values and return value in zip dictionary format."""
        if not (node_key_pair):
            return {}
        if self._subscription_enabled:
            # Only inspect library state here; no cyclic PLC Read service.
            await self.client.check_connection()
            if self._subscription_cache is None:
                self._subscription_cache = SubscriptionCache(
                    self.client, self._publishing_interval,
                    lambda key, dv: self._store(self.cache_val, key, dv),
                )
            nodes = {key: self._node(nodeid) for key, nodeid in node_key_pair.items()}
            if isinstance(self.client, SerializedClient):
                async with self.client.service_lock:
                    await self._subscription_cache.sync(nodes)
            else:
                await self._subscription_cache.sync(nodes)
            return dict(self.cache_val)
        data = dict(self.cache_val)
        items = list(node_key_pair.items())
        succeeded = 0
        for offset in range(0, len(items), self._read_chunk_size):
            chunk = items[offset : offset + self._read_chunk_size]
            try:
                nodes = [self._node(nodeid) for _key, nodeid in chunk]
                results = await self.client.read_attributes(nodes)
                for (key, _nodeid), data_value in zip(chunk, results, strict=True):
                    self._store(data, key, data_value)
                succeeded += len(chunk)
                continue
            except ConnectionError:
                # The session is gone: let the wrapper reset the client.
                # Falling back to single-node reads would only repeat the
                # error forever and never reconnect.
                raise
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "OPC UA batch read failed for %s @ %s, falling back to single-node reads: %s",
                    self.hub_name,
                    self.hub_url,
                    err,
                )

            for key, nodeid in chunk:
                try:
                    results = await self.client.read_attributes([self._node(nodeid)])
                    self._store(data, key, results[0])
                    succeeded += 1
                except ConnectionError:
                    raise
                except Exception as err:  # noqa: BLE001
                    _LOGGER.error(
                        "OPC UA read failed for %s node %s (%s): %s",
                        self.hub_name,
                        key,
                        nodeid,
                        err,
                    )
                    data.pop(key, None)
        if items and not succeeded:
            # Nothing could be read: treat it as a broken connection, so the
            # next poll starts with a fresh client instead of a stuck one.
            raise ConnectionError(f"No node could be read from {self.hub_url}")
        self.cache_val = data
        return self.cache_val

    @asyncua_wrapper
    async def set_value(self, nodeid: str, value: Any) -> bool:
        """Get node variant type automatically and set the value."""
        if isinstance(self.client, SerializedClient):
            async with self.client.service_lock:
                result = await self._write_value(nodeid, value)
                self.client.service_completed()
                return result
        return await self._write_value(nodeid, value)

    async def _write_value(self, nodeid: str, value: Any) -> bool:
        node = self._node(nodeid)
        node_type = await node.read_data_type_as_variant_type()
        try:
            if node_type in (ua.VariantType.Float, ua.VariantType.Double):
                value = round(float(value), ANALOG_DECIMAL_PLACES)
            elif node_type in _INTEGER_VARIANT_TYPES:
                # Service calls and number entities pass floats (e.g. 1.0), which
                # string_to_variant cannot parse for integer types.
                number = float(value)
                if not number.is_integer():
                    raise ValueError(f"{value!r} is not an integer")
                value = int(number)
        except (TypeError, ValueError) as err:
            raise InvalidWriteValue(
                f"Cannot write {value!r} to {nodeid} ({node_type.name}): {err}"
            ) from err
        var = ua.Variant(
            ua_utils.string_to_variant(
                string=str(value),
                vtype=node_type,
            )
        )
        await node.write_value(DataValue(var))
        return True


class AsyncuaCoordinator(DataUpdateCoordinator):
    """Coordinator to manage fetching data using OpcuaHub from OPCUA server."""

    def __init__(
        self,
        hass: HomeAssistant,
        name: str,
        hub: OpcuaHub,
        update_interval_in_second: timedelta = DEFAULT_SCAN_INTERVAL,
    ) -> None:
        """Initialize the coordinator."""
        self._hub = hub
        self._sensors: list = []
        self._node_key_pair: dict[str, str] = {}
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            name=name,
            update_interval=update_interval_in_second,
        )

    @property
    def hub(self) -> OpcuaHub:
        """Return OpcuaHub class."""
        return self._hub

    @property
    def sensors(self) -> list:
        """Return all sensors mapped to the OpcuaHub."""
        return self._sensors

    @property
    def node_key_pair(self) -> dict:
        """Return all the node key pairs mapped to the OpcuaHub."""
        return self._node_key_pair

    def add_sensors(self, sensors: list[dict[str, str]]) -> bool:
        """Add new sensors to the sensor list."""
        self._sensors.extend(sensors)
        for _idx_sensor, val_sensor in enumerate(self._sensors):
            self._node_key_pair[val_sensor[CONF_NODE_NAME]] = val_sensor[CONF_NODE_ID]
        return True

    async def _async_update_data(self) -> dict[str, Any]:
        """Update the state of the sensor."""
        vals = await self.hub.get_values(node_key_pair=self.node_key_pair)
        if not self.hub.connected:
            return {}
        return {**vals} if vals is not None else {}


class AsyncuaEntity(CoordinatorEntity[AsyncuaCoordinator]):
    """Base of all entities that show the value of a node."""

    @property
    def available(self) -> bool:
        """Return False while the hub is offline or the node cannot be read.

        A node with a bad StatusCode stays available with an unknown state.
        """
        return super().available and self._attr_name in (self.coordinator.data or {})
