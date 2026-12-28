"""End-to-end tests against a local OPC UA server."""

import asyncio

from asyncua import ua
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
import pytest

from custom_components.asyncua.config_flow import AsyncuaConfigFlow

DEVICE = {"device_identifier": "boiler", "device_name": "Boiler"}


def node(name, **extra):
    """Return the YAML of one node."""
    return {
        "name": name,
        "unique_id": f"uid_{name}",
        "hub": "plc",
        "nodeid": f"nsu=urn:test:plant;s={name}",
        **extra,
    }


def hub(url, **extra):
    """Return the YAML of a hub with one entity per platform."""
    return {
        "name": "plc",
        "url": url,
        "scan_interval": 1,
        "sensors": [
            {
                "nodes": [
                    node(
                        "temperature",
                        unit_of_measurement="°C",
                        device_class="temperature",
                        state_class="measurement",
                        **DEVICE,
                    ),
                    node("firmware", **DEVICE),
                ]
            }
        ],
        "binary_sensors": [{"nodes": [node("running", **DEVICE)]}],
        "numbers": [{"nodes": [node("setpoint", min_value=5, max_value=30, **DEVICE)]}],
        "selects": [
            {
                "nodes": [
                    node(
                        "mode",
                        options=["Auto", "Eco"],
                        value_map={"0": "Auto", "1": "Eco"},
                        write_map={"Auto": 0, "Eco": 1},
                        **DEVICE,
                    )
                ]
            }
        ],
        "buttons": [{"nodes": [node("reset", **DEVICE)]}],
        **extra,
    }


async def wait_state(hass, name, expected, timeout=4):
    """Wait until the entity of a node (by unique id) has a state."""
    platform, _, key = name.partition(".")
    state = None
    for _ in range(int(timeout / 0.05)):
        entity_id = er.async_get(hass).async_get_entity_id(
            platform, "asyncua", f"uid_{key}"
        )
        state = hass.states.get(entity_id) if entity_id else None
        if state is not None and state.state == expected:
            return state
        await asyncio.sleep(0.05)
    raise AssertionError(f"{name}: {state} != {expected}")


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"subscription": True, "publishing_interval": 100},
        {"serialize_requests": True, "subscription": True},
    ],
    ids=["polling", "subscription", "serialized"],
)
async def test_all_platforms(hass, opcua, extra):
    """Every platform shows, writes and follows values, grouped in one device."""
    url, nodes = opcua
    assert await async_setup_component(
        hass, "asyncua", {"asyncua": [hub(url, **extra)]}
    )
    state = await wait_state(hass, "sensor.temperature", "21.5")
    assert state.attributes["state_class"] == "measurement"
    await wait_state(hass, "sensor.firmware", "V1.2.3")
    await wait_state(hass, "binary_sensor.running", "on")
    await wait_state(hass, "select.mode", "Eco")
    await wait_state(hass, "number.setpoint", "20.0")

    devices = [
        d for d in dr.async_get(hass).devices if ("asyncua", "boiler") in d.identifiers
    ]
    assert [d.name for d in devices] == ["Boiler"]
    assert len(er.async_entries_for_device(er.async_get(hass), devices[0].id)) == 6

    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": (await wait_state(hass, "number.setpoint", "20.0")).entity_id,
            "value": 22.5,
        },
        blocking=True,
    )
    assert await nodes["setpoint"].read_value() == 22.5
    await hass.services.async_call(
        "select",
        "select_option",
        {
            "entity_id": (await wait_state(hass, "select.mode", "Eco")).entity_id,
            "option": "Auto",
        },
        blocking=True,
    )
    assert await nodes["mode"].read_value() == 0
    await hass.services.async_call(
        "button",
        "press",
        {
            "entity_id": er.async_get(hass).async_get_entity_id(
                "button", "asyncua", "uid_reset"
            )
        },
        blocking=True,
    )
    assert await nodes["reset"].read_value() is True


async def test_scan_interval_is_optional(hass, opcua):
    """A hub without scan_interval must load."""
    config = hub(opcua[0])
    del config["scan_interval"]
    assert await async_setup_component(hass, "asyncua", {"asyncua": [config]})
    await wait_state(hass, "sensor.temperature", "21.5")


async def test_legacy_platform_yaml(hass, opcua, monkeypatch):
    """`sensor: - platform: asyncua` works, even if its hub is imported slowly."""
    import_step = AsyncuaConfigFlow.async_step_import

    async def slow_import(self, import_config):
        await asyncio.sleep(0.3)
        return await import_step(self, import_config)

    monkeypatch.setattr(AsyncuaConfigFlow, "async_step_import", slow_import)
    url, _ = opcua
    config = {
        "asyncua": [{"name": "plc", "url": url, "scan_interval": 1}],
        "sensor": [{"platform": "asyncua", "nodes": [node("temperature")]}],
    }
    # The sensor component loads the platform, which sets up the integration.
    assert await async_setup_component(hass, "sensor", config)
    await wait_state(hass, "sensor.temperature", "21.5")


async def test_default_state_class(hass, opcua):
    """Numbers are measurements by default, as in the original integration."""
    url, nodes = opcua
    config = hub(url)
    config["sensors"][0]["nodes"] = [
        node("temperature"),
        node("firmware"),
        {**node("temperature"), "name": "off", "unique_id": "uid_off"}
        | {"state_class": "none"},
        {**node("temperature"), "name": "total", "unique_id": "uid_total"}
        | {"state_class": "total_increasing"},
    ]
    assert await async_setup_component(hass, "asyncua", {"asyncua": [config]})
    state = await wait_state(hass, "sensor.temperature", "21.5")
    assert state.attributes["state_class"] == "measurement"
    state = await wait_state(hass, "sensor.firmware", "V1.2.3")
    assert "state_class" not in state.attributes
    state = await wait_state(hass, "sensor.off", "21.5")
    assert "state_class" not in state.attributes
    state = await wait_state(hass, "sensor.total", "21.5")
    assert state.attributes["state_class"] == "total_increasing"

    # NaN is unknown and does not turn the statistics off.
    await nodes["temperature"].write_value(float("nan"))
    await wait_state(hass, "sensor.temperature", "unknown")
    await nodes["temperature"].write_value(22.0)
    state = await wait_state(hass, "sensor.temperature", "22.0")
    assert state.attributes["state_class"] == "measurement"


async def test_option_removed_from_yaml(hass, opcua):
    """Options removed from YAML disappear from the stored entry."""
    base = {"manufacturer": "", "model": ""}
    flow = hass.config_entries.flow
    first = hub(opcua[0], username="user", password="pw", reconnect_interval=5, **base)
    assert await async_setup_component(hass, "asyncua", {"asyncua": []})
    await flow.async_init("asyncua", context={"source": "import"}, data=first)
    second = hub(opcua[0], **base)
    await flow.async_init("asyncua", context={"source": "import"}, data=second)
    await hass.async_block_till_done()
    assert "username" not in hass.config_entries.async_entries("asyncua")[0].data


async def test_replaces_takes_over_entity_id(hass, opcua):
    """`replaces` adopts the entity_id of an orphaned entity."""
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", "modbus", "old", suggested_object_id="old_temperature"
    )
    config = hub(opcua[0])
    config["sensors"][0]["nodes"][0]["replaces"] = "sensor.old_temperature"
    assert await async_setup_component(hass, "asyncua", {"asyncua": [config]})
    await wait_state(hass, "sensor.temperature", "21.5")
    assert hass.states.get("sensor.old_temperature").state == "21.5"
    assert registry.async_get("sensor.old_temperature").platform == "asyncua"


async def test_switch_and_bad_write(hass, opcua, caplog):
    """A switch writes; an impossible value is rejected without a reconnect."""
    url, nodes = opcua
    config = {
        "name": "plc",
        "url": url,
        "scan_interval": 1,
        "switches": [{"nodes": [node("running")]}],
        "numbers": [{"nodes": [node("mode")]}],
    }
    assert await async_setup_component(hass, "asyncua", {"asyncua": [config]})
    switch = await wait_state(hass, "switch.running", "on")
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch.entity_id}, blocking=True
    )
    assert await nodes["running"].read_value() is False

    coordinator = hass.data["asyncua"]["plc"]
    client = coordinator.hub.client
    data = {"hub": "plc", "nodeid": "nsu=urn:test:plant;s=mode", "value": 1.5}
    await hass.services.async_call("asyncua", "set_value", data, blocking=True)
    assert "OPC UA write rejected" in caplog.text
    assert coordinator.hub.client is client and coordinator.hub.connected
    await hass.services.async_call(
        "asyncua", "set_value", {**data, "value": 2.0}, blocking=True
    )
    assert await nodes["mode"].read_value() == 2


async def test_bad_status_is_unknown_and_reconnect(hass, opcua):
    """Bad quality gives `unknown`; a dropped session is replaced."""
    url, nodes = opcua
    config = {
        "name": "plc",
        "url": url,
        "scan_interval": 1,
        "sensors": [{"nodes": [node("temperature")]}],
    }
    assert await async_setup_component(hass, "asyncua", {"asyncua": [config]})
    await wait_state(hass, "sensor.temperature", "21.5")
    coordinator = hass.data["asyncua"]["plc"]

    await nodes["temperature"].write_value(
        ua.DataValue(StatusCode=ua.StatusCode(ua.StatusCodes.BadSensorFailure))
    )
    await coordinator.async_refresh()
    state = await wait_state(hass, "sensor.temperature", "unknown")
    assert state.attributes["opcua_status"] == "BadSensorFailure"

    await nodes["temperature"].write_value(33.0)
    coordinator.hub.client.disconnect_socket()
    await coordinator.async_refresh()  # notices the loss
    await wait_state(hass, "sensor.temperature", "unavailable")
    await coordinator.async_refresh()  # reconnects
    await wait_state(hass, "sensor.temperature", "33.0")
