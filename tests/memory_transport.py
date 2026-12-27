"""In-memory replacement for the TCP transport of an event loop.

Lets the real asyncua client and server talk without opening sockets. Set
OPCUA_TEST_TCP=1 to run the same tests over real TCP on localhost.
"""

import asyncio


class _Transport(asyncio.Transport):
    def __init__(self, loop, address):
        super().__init__({"peername": address, "sockname": address})
        self._loop = loop
        self._closing = False
        self.protocol = None
        self.peer = None

    def write(self, data):
        if not self._closing:
            self._loop.call_soon(self.peer._receive, bytes(data))

    def _receive(self, data):
        if not self._closing:
            self.protocol.data_received(data)

    def is_closing(self):
        return self._closing

    def close(self):
        for end in (self, self.peer):
            if not end._closing:
                end._closing = True
                self._loop.call_soon(end.protocol.connection_lost, None)

    abort = close


class _Server:
    sockets = ()

    def __init__(self, listeners, key):
        self._listeners = listeners
        self._key = key

    def close(self):
        self._listeners.pop(self._key, None)

    async def wait_closed(self):
        """Nothing to wait for."""


def install(loop):
    """Route create_server/create_connection of this loop through memory."""
    listeners = {}

    async def create_server(factory, host=None, port=None, **_kwargs):
        listeners[port] = factory
        return _Server(listeners, port)

    async def create_connection(factory, host=None, port=None, **_kwargs):
        if port not in listeners:
            raise ConnectionRefusedError(f"nothing listens on port {port}")
        ends = [_Transport(loop, ("127.0.0.1", port)) for _ in range(2)]
        ends[0].peer, ends[1].peer = ends[1], ends[0]
        ends[1].protocol = listeners[port]()
        ends[0].protocol = factory()
        ends[1].protocol.connection_made(ends[1])
        ends[0].protocol.connection_made(ends[0])
        return ends[0], ends[0].protocol

    loop.create_server = create_server
    loop.create_connection = create_connection
