"""Fixtures: a real OPC UA server on localhost."""

import asyncio
import os
import socket

from asyncua import Server, ua
import pytest
import pytest_asyncio

import custom_components  # noqa: F401  (before the plugin's own test package)

from . import memory_transport


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the integration from custom_components."""


@pytest.fixture
def expected_lingering_tasks():
    """The asyncua client/server own short-lived background tasks."""
    return True


@pytest.fixture
def expected_lingering_timers():
    """Allow asyncua's own timers."""
    return True


@pytest_asyncio.fixture
async def opcua(hass, request):
    """Run an OPC UA server with a few nodes; yields (url, nodes)."""
    port = 4840
    if os.environ.get("OPCUA_TEST_TCP"):
        request.getfixturevalue("socket_enabled")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
    else:
        memory_transport.install(asyncio.get_running_loop())
    server = Server()
    await server.init()
    url = f"opc.tcp://127.0.0.1:{port}/"
    server.set_endpoint(url)
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    index = await server.register_namespace("urn:test:plant")
    nodes = {}
    for name, value, vtype in (
        ("temperature", 21.5, ua.VariantType.Double),
        ("firmware", "V1.2.3", ua.VariantType.String),
        ("running", True, ua.VariantType.Boolean),
        ("mode", 1, ua.VariantType.Int16),
        ("setpoint", 20.0, ua.VariantType.Float),
        ("reset", False, ua.VariantType.Boolean),
    ):
        node = await server.nodes.objects.add_variable(
            ua.NodeId(name, index), name, value, vtype
        )
        await node.set_writable()
        nodes[name] = node
    async with server:
        yield url, nodes


@pytest.fixture(name="mock_bluetooth_adapters", scope="session")
def mock_bluetooth_adapters_fixture():
    """Bluetooth is not used; the plugin's mock depends on library internals."""
