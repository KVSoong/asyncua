"""One server-side subscription and a local DataValue cache per hub."""

import logging

from asyncua import ua

_LOGGER = logging.getLogger(__name__)


class SubscriptionCache:
    """Manage monitored items without turning cache refreshes into Read calls."""

    def __init__(self, client, period_ms, store):
        self.client = client
        self.period_ms = period_ms
        self.store = store
        self.subscription = None
        self.keys = {}
        self.registered = set()
        self.values = {}
        self.failure = None
        self.closed = False

    async def sync(self, nodes_by_key):
        if self.failure is not None:
            raise self.failure
        # Register aliases before awaiting the server: initial values may arrive
        # before CreateMonitoredItems returns.
        pending = {}
        for key, node in nodes_by_key.items():
            nodeid = node.nodeid.to_string()
            aliases = self.keys.setdefault(nodeid, set())
            if key not in aliases and nodeid in self.values:
                self.store(key, self.values[nodeid])
            aliases.add(key)
            if nodeid not in self.registered:
                pending[nodeid] = node
        if self.subscription is None:
            params = ua.CreateSubscriptionParameters()
            params.RequestedPublishingInterval = self.period_ms
            params.RequestedLifetimeCount = 60
            params.RequestedMaxKeepAliveCount = 5
            params.MaxNotificationsPerPublish = 0
            params.PublishingEnabled = True
            params.Priority = 0
            self.subscription = await self.client.create_subscription(params, self)
        items = list(pending.items())
        for offset in range(0, len(items), 32):
            chunk = items[offset:offset + 32]
            results = await self.subscription.subscribe_data_change(
                [node for _, node in chunk], queuesize=1,
                sampling_interval=self.period_ms,
            )
            if len(results) != len(chunk):
                raise ConnectionError("Incomplete CreateMonitoredItems response")
            for (nodeid, _), result in zip(chunk, results, strict=True):
                self.registered.add(nodeid)
                if isinstance(result, ua.StatusCode) and not result.is_good():
                    # Rejecting one NodeId must not cause a reconnect storm.
                    dv = ua.DataValue(StatusCode=result)
                    self.values[nodeid] = dv
                    for key in self.keys[nodeid]:
                        self.store(key, dv)
                    _LOGGER.warning("OPC UA monitored item rejected: %s (%s)", nodeid, result.name)

    def datachange_notification(self, node, value, data):
        if self.closed:
            return
        dv = data.monitored_item.Value
        nodeid = node.nodeid.to_string()
        self.values[nodeid] = dv
        for key in self.keys.get(nodeid, ()):
            self.store(key, dv)
        completed = getattr(self.client, "service_completed", None)
        if completed is not None:
            completed()

    def status_change_notification(self, status):
        code = status.Status
        if code.is_bad():
            self.failure = ua.UaStatusCodeError(code.value)

    async def close(self):
        self.closed = True
        subscription, self.subscription = self.subscription, None
        if subscription is not None:
            await subscription.delete()
