"""Serialize services and channel renewal for constrained OPC UA servers."""

import asyncio
import time

from asyncua import Client
from asyncua.client.ua_client import UaClientState


class SerializedClient(Client):
    """Keep renewal, reads, writes and health probes from overlapping.

    This adapter targets asyncua 2.2.0's health hook. The dependency is pinned
    because that hook is private; upgrade only with the renewal regression test.
    """

    def __init__(self, url, timeout=4, *args, **kwargs):
        super().__init__(url, timeout, *args, **kwargs)
        # asyncua 2.2.0 does not retain Client.timeout as _request_timeout.
        # Keep our own copy for the serialized idle health probe.
        self._request_timeout = timeout
        self.service_lock = asyncio.Lock()
        self._last_service_at = float("-inf")

    def service_completed(self):
        """A completed session service is also proof that the server is alive."""
        self._last_service_at = time.monotonic()

    async def open_secure_channel(self, renew=False):
        async with self.service_lock:
            return await super().open_secure_channel(renew=renew)

    async def read_attributes(self, *args, **kwargs):
        async with self.service_lock:
            result = await super().read_attributes(*args, **kwargs)
            self.service_completed()
            return result

    async def _wait_for_health_signal(self):
        # Do not count another service's execution/renewal as probe time.
        await asyncio.sleep(self._watchdog_intervall)
        async with self.service_lock:
            if self.uaclient.state is not UaClientState.CONNECTED:
                return
            if time.monotonic() - self._last_service_at < max(
                self._watchdog_intervall * 2, 2
            ):
                return
            # Respect the configured service timeout without falsifying the
            # server's negotiated session lifetime. Idle clients still probe.
            await asyncio.wait_for(
                self.nodes.server_state.read_value(), timeout=self._request_timeout
            )
            self.service_completed()
