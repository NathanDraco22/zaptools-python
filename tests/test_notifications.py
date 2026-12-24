import asyncio
import json
from typing import Any

import pytest

from zaptools.connectors import SanicNotificationConnector
from zaptools.core import EventCaller, EventProcessor
from zaptools.core.events import EventBook, EventRegister
from zaptools.core.websocket_connection import WebSocketConnection
from zaptools.notifications import (
    ALL_CHANNEL,
    NOTIFICATION_EVENT,
    SUBSCRIBE_EVENT,
    UNSUBSCRIBE_EVENT,
    NotificationChannel,
    NotificationEvent,
    NotificationStatus,
    NotificationType,
    normalize_channel,
)


class FakeAdapter:
    websocket: Any = None

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, Any, dict[str, Any] | None]] = []
        self.closed = False
        self.fail = fail

    async def start_connection(self) -> None:
        pass

    async def recv_json(self) -> dict[str, Any]:
        return {}

    async def send_event(
        self,
        event_name: str,
        payload: Any,
        headers: dict[str, Any] | None = None,
    ) -> None:
        if self.fail:
            raise ConnectionError("send failed")
        self.sent.append((event_name, payload, headers))

    async def close(self) -> None:
        self.closed = True

    async def json_event_stream(self):
        yield {}


class FakeSanicWebSocket:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []

    async def recv(self) -> str:
        item = await self.incoming.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self) -> None:
        pass


def test_normalize_channel():
    assert normalize_channel("") == ALL_CHANNEL
    assert normalize_channel("   ") == ALL_CHANNEL
    assert normalize_channel(None) == ALL_CHANNEL
    assert normalize_channel("*all*") == ALL_CHANNEL
    assert normalize_channel(" orders ") == "orders"


def test_notification_event_round_trip():
    message = NotificationEvent(
        type=NotificationType.MESSAGE,
        payload={"id": 1},
        headers={"source": "test"},
        channel="orders",
    )
    restored = NotificationEvent.from_dict(message.to_dict())
    assert restored.type is NotificationType.MESSAGE
    assert restored.status is None
    assert restored.payload == {"id": 1}
    assert restored.headers == {"source": "test"}
    assert restored.channel == "orders"

    status = NotificationEvent(
        type=NotificationType.STATUS,
        status=NotificationStatus.CONNECTED,
    )
    restored_status = NotificationEvent.from_dict(status.to_dict())
    assert restored_status.type is NotificationType.STATUS
    assert restored_status.status is NotificationStatus.CONNECTED
    assert restored_status.headers == {}
    assert restored_status.payload is None


def test_notification_event_invalid_data():
    with pytest.raises(ValueError):
        NotificationEvent.from_dict({"type": "unknown"})
    with pytest.raises(ValueError):
        NotificationEvent.from_dict({"type": "status", "status": "unknown"})


def test_notification_channel_has_isolated_event_book():
    user_book = EventBook()
    user_register = EventRegister(user_book)

    async def user_connected(ctx):
        pass

    user_register.on_event("connected")(user_connected)

    channel = NotificationChannel()
    assert channel.event_book is not user_book
    assert channel.event_book.get_event("connected") is not user_book.get_event("connected")
    assert channel.event_book.get_event(SUBSCRIBE_EVENT) is not None
    assert user_book.get_event(SUBSCRIBE_EVENT) is None
    assert EventBook().event_records is not EventBook().event_records


def test_dynamic_channels_and_notify():
    async def scenario():
        channel = NotificationChannel()
        adapter1 = FakeAdapter()
        adapter2 = FakeAdapter()
        conn1 = WebSocketConnection("conn-1", adapter1)
        conn2 = WebSocketConnection("conn-2", adapter2)
        channel.add_connection(conn1)
        channel.add_connection(conn2)

        # Notifying an unknown channel is a no-op and does not create it.
        assert await channel.notify("orders", {"n": 1}) == 0
        assert channel._channels == {}
        assert adapter1.sent == []

        # Subscribing creates the channel dynamically.
        channel.subscribe(conn1, "orders")
        assert channel._channels == {"orders": {"conn-1"}}

        # Subscribing to empty/"*all*" is a no-op.
        channel.subscribe(conn1, "")
        assert channel._channels == {"orders": {"conn-1"}}

        # A concrete channel only reaches its subscribers.
        assert await channel.notify("orders", {"n": 2}, {"source": "test"}) == 1
        event_name, payload, _ = adapter1.sent[-1]
        assert event_name == NOTIFICATION_EVENT
        notification = NotificationEvent.from_dict(payload)
        assert notification.type is NotificationType.MESSAGE
        assert notification.channel == "orders"
        assert notification.payload == {"n": 2}
        assert notification.headers == {"source": "test"}
        assert adapter2.sent == []

        # "*all*" reaches every connection, even subscribed ones.
        assert await channel.notify("", {"n": 3}) == 2
        assert len(adapter1.sent) == 2
        assert len(adapter2.sent) == 1
        all_notification = NotificationEvent.from_dict(adapter2.sent[-1][1])
        assert all_notification.channel == ALL_CHANNEL
        assert all_notification.payload == {"n": 3}
        assert NotificationEvent.from_dict(adapter1.sent[-1][1]).channel == ALL_CHANNEL

        # A connection can subscribe to multiple concrete channels.
        channel.subscribe(conn1, "alerts")
        channel.subscribe(conn2, "alerts")
        assert await channel.notify("alerts", {"n": 4}) == 2

        # Unsubscribing the last member removes the channel.
        channel.unsubscribe(conn1, "orders")
        assert "orders" not in channel._channels
        assert await channel.notify("orders", {"n": 5}) == 0

        # Removing a connection cleans up its subscriptions.
        channel.remove_connection(conn2)
        assert channel._channels == {"alerts": {"conn-1"}}
        assert await channel.notify("", {"n": 6}) == 1
        assert await channel.notify("alerts", {"n": 7}) == 1
        assert NotificationEvent.from_dict(adapter1.sent[-1][1]).channel == "alerts"

        channel.remove_connection(conn1)
        assert channel._channels == {}
        assert await channel.notify("", {"n": 8}) == 0
        assert await channel.notify("alerts", {"n": 9}) == 0

    asyncio.run(scenario())


def test_notify_isolates_send_errors():
    async def scenario():
        channel = NotificationChannel()
        failing = FakeAdapter(fail=True)
        working = FakeAdapter()
        channel.add_connection(WebSocketConnection("fail", failing))
        channel.add_connection(WebSocketConnection("ok", working))

        delivered = await channel.notify("", {"n": 1})
        assert delivered == 1
        assert len(working.sent) == 1
        assert failing.sent == []

    asyncio.run(scenario())


def test_connected_and_error_status_notifications():
    async def scenario():
        channel = NotificationChannel()
        adapter = FakeAdapter()
        connection = WebSocketConnection("conn-1", adapter)
        channel.add_connection(connection)
        processor = EventProcessor(connection, EventCaller(channel.event_book))

        await processor.notify_connected()
        connected = NotificationEvent.from_dict(adapter.sent[-1][1])
        assert connected.type is NotificationType.STATUS
        assert connected.status is NotificationStatus.CONNECTED

        await processor.notify_error("some_event", "boom")
        error = NotificationEvent.from_dict(adapter.sent[-1][1])
        assert error.type is NotificationType.STATUS
        assert error.status is NotificationStatus.ERROR
        assert "boom" in error.payload

        # The server does not send a disconnected notification.
        await processor.notify_disconnected()
        assert len(adapter.sent) == 2

    asyncio.run(scenario())


def test_sanic_notification_connector():
    async def scenario():
        channel = NotificationChannel()
        websocket = FakeSanicWebSocket()
        connector = SanicNotificationConnector(channel, websocket, connection_id="sanic-1")
        task = asyncio.create_task(connector.start())

        for _ in range(100):
            if websocket.sent:
                break
            await asyncio.sleep(0.01)
        assert websocket.sent
        connected = NotificationEvent.from_dict(websocket.sent[0]["payload"])
        assert connected.type is NotificationType.STATUS
        assert connected.status is NotificationStatus.CONNECTED

        await websocket.incoming.put(
            json.dumps({"eventName": SUBSCRIBE_EVENT, "payload": {"channel": "orders"}})
        )

        delivered = 0
        for _ in range(100):
            delivered = await channel.notify("orders", {"n": 1})
            if delivered:
                break
            await asyncio.sleep(0.01)
        assert delivered == 1
        message = NotificationEvent.from_dict(websocket.sent[-1]["payload"])
        assert message.type is NotificationType.MESSAGE
        assert message.channel == "orders"
        assert message.payload == {"n": 1}

        await websocket.incoming.put(
            json.dumps({"eventName": UNSUBSCRIBE_EVENT, "payload": {"channel": "orders"}})
        )
        await websocket.incoming.put(ConnectionError("closed"))
        await asyncio.wait_for(task, timeout=2.0)

        assert await channel.notify("orders", {"n": 2}) == 0
        assert await channel.notify("", {"n": 3}) == 0
        assert channel._channels == {}
        assert connector.channel is channel

    asyncio.run(scenario())
