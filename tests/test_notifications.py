import asyncio
import json
from typing import Any

import pytest

from zaptools.client import ZapNotificationClient
from zaptools.connectors import SanicNotificationConnector, _NotificationEventCaller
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


def test_event_register_has_isolated_default_event_book():
    register_a = EventRegister()
    register_b = EventRegister()
    assert register_a._event_book is not register_b._event_book

    calls_a: list[str] = []
    calls_b: list[str] = []

    async def handler_a(ctx):
        calls_a.append(ctx.event_name)

    async def handler_b(ctx):
        calls_b.append(ctx.event_name)

    register_a.on_event("only_a")(handler_a)
    register_b.on_event("only_b")(handler_b)

    assert register_a._event_book.get_event("only_a") is not None
    assert register_b._event_book.get_event("only_a") is None
    assert register_b._event_book.get_event("only_b") is not None
    assert register_a._event_book.get_event("only_b") is None

    async def scenario():
        processor_b = EventProcessor(
            WebSocketConnection("conn-b", FakeAdapter()),
            EventCaller(register_b._event_book),
        )
        await processor_b.intercept_data({"eventName": "only_a", "payload": {}})
        assert calls_a == []
        assert calls_b == []

        processor_a = EventProcessor(
            WebSocketConnection("conn-a", FakeAdapter()),
            EventCaller(register_a._event_book),
        )
        await processor_a.intercept_data({"eventName": "only_b", "payload": {}})
        assert calls_a == []
        assert calls_b == []

        await processor_a.intercept_data({"eventName": "only_a", "payload": {}})
        await processor_b.intercept_data({"eventName": "only_b", "payload": {}})
        assert calls_a == ["only_a"]
        assert calls_b == ["only_b"]

    asyncio.run(scenario())


def test_event_register_shares_explicit_event_book():
    shared_book = EventBook()
    register_a = EventRegister(shared_book)
    register_b = EventRegister(shared_book)

    assert register_a._event_book is shared_book
    assert register_b._event_book is shared_book

    async def handler_a(ctx):
        pass

    async def handler_b(ctx):
        pass

    register_a.on_event("from_a")(handler_a)
    register_b.on_event("from_b")(handler_b)

    assert shared_book.get_event("from_a") is not None
    assert shared_book.get_event("from_b") is not None
    assert register_a._event_book.get_event("from_b") is not None
    assert register_b._event_book.get_event("from_a") is not None


def test_notification_event_caller_is_event_caller():
    channel = NotificationChannel()
    assert isinstance(_NotificationEventCaller(channel), EventCaller)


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


def test_notification_client_send_requires_connection():
    async def scenario():
        client = ZapNotificationClient()
        with pytest.raises(
            Exception,
            match="ZapNotificationClient is not connected to the server",
        ):
            await client.send("chat", {"text": "hola"})

    asyncio.run(scenario())


def test_notification_client_send_encodes_event_data():
    async def scenario():
        client = ZapNotificationClient()

        class FakeClientConnection:
            def __init__(self) -> None:
                self.sent: list[str] = []

            async def send(self, data: str) -> None:
                self.sent.append(data)

        connection = FakeClientConnection()
        client._conn = connection

        await client.send("chat", {"text": "hola"}, {"trace": "abc"})
        await client.send("plain", None)

        assert json.loads(connection.sent[0]) == {
            "eventName": "chat",
            "payload": {"text": "hola"},
            "headers": {"trace": "abc"},
        }
        assert json.loads(connection.sent[1]) == {
            "eventName": "plain",
            "payload": None,
            "headers": {},
        }

    asyncio.run(scenario())


def test_notification_dispatcher_routes_reserved_events_only_to_channel():
    async def scenario():
        channel = NotificationChannel()
        register = EventRegister()
        user_events: list[Any] = []

        @register.on_event(SUBSCRIBE_EVENT)
        async def user_subscribe(ctx):
            user_events.append(ctx.event_name)

        @register.on_event(UNSUBSCRIBE_EVENT)
        async def user_unsubscribe(ctx):
            user_events.append(ctx.event_name)

        @register.on_event("chat")
        async def user_chat(ctx):
            user_events.append((ctx.event_name, ctx.payload, ctx.headers))

        adapter = FakeAdapter()
        connection = WebSocketConnection("conn-1", adapter)
        channel.add_connection(connection)
        processor = EventProcessor(
            connection,
            _NotificationEventCaller(channel, register),
        )

        await processor.intercept_data(
            {"eventName": SUBSCRIBE_EVENT, "payload": {"channel": "orders"}}
        )
        assert channel._channels == {"orders": {"conn-1"}}
        assert user_events == []

        await processor.intercept_data(
            {
                "eventName": "chat",
                "payload": {"text": "hola"},
                "headers": {"trace": "abc"},
            }
        )
        assert user_events == [("chat", {"text": "hola"}, {"trace": "abc"})]

        await processor.intercept_data(
            {"eventName": UNSUBSCRIBE_EVENT, "payload": {"channel": "orders"}}
        )
        assert channel._channels == {}
        assert len(user_events) == 1

    asyncio.run(scenario())


def test_notification_dispatcher_keeps_status_events_with_register():
    async def scenario():
        channel = NotificationChannel()
        register = EventRegister()
        user_events: list[Any] = []

        @register.on_event("connected")
        async def user_connected(ctx):
            user_events.append("connected")

        @register.on_event("error")
        async def user_error(ctx):
            user_events.append(("error", ctx.payload))

        adapter = FakeAdapter()
        connection = WebSocketConnection("conn-1", adapter)
        channel.add_connection(connection)
        processor = EventProcessor(
            connection,
            _NotificationEventCaller(channel, register),
        )

        await processor.notify_connected()
        connected = NotificationEvent.from_dict(adapter.sent[-1][1])
        assert connected.type is NotificationType.STATUS
        assert connected.status is NotificationStatus.CONNECTED
        assert user_events == ["connected"]

        await processor.notify_error("some_event", "boom")
        error = NotificationEvent.from_dict(adapter.sent[-1][1])
        assert error.type is NotificationType.STATUS
        assert error.status is NotificationStatus.ERROR
        assert "boom" in error.payload
        assert user_events[-1][0] == "error"
        assert "boom" in user_events[-1][1]

    asyncio.run(scenario())


def test_notification_dispatcher_user_handler_error_sends_status_error():
    async def scenario():
        channel = NotificationChannel()
        register = EventRegister()
        errors_seen: list[Any] = []

        @register.on_event("explode")
        async def user_explode(ctx):
            raise RuntimeError("boom from handler")

        @register.on_event("error")
        async def user_error(ctx):
            errors_seen.append(ctx.payload)

        adapter = FakeAdapter()
        connection = WebSocketConnection("conn-1", adapter)
        channel.add_connection(connection)
        processor = EventProcessor(
            connection,
            _NotificationEventCaller(channel, register),
        )

        await processor.intercept_data({"eventName": "explode", "payload": {}})

        error = NotificationEvent.from_dict(adapter.sent[-1][1])
        assert error.type is NotificationType.STATUS
        assert error.status is NotificationStatus.ERROR
        assert "explode" in error.payload
        assert "boom from handler" in error.payload
        assert errors_seen
        assert "boom from handler" in errors_seen[-1]

    asyncio.run(scenario())


def test_sanic_notification_connector_with_register():
    async def scenario():
        channel = NotificationChannel()
        register = EventRegister()
        handled: list[Any] = []

        @register.on_event("chat")
        async def user_chat(ctx):
            handled.append((ctx.payload, ctx.headers))
            await ctx.connection.send("chat_ack", {"ok": True})

        @register.on_event(SUBSCRIBE_EVENT)
        async def user_subscribe(ctx):
            handled.append("subscribe")

        @register.on_event("explode")
        async def user_explode(ctx):
            raise RuntimeError("boom from connector handler")

        websocket = FakeSanicWebSocket()
        connector = SanicNotificationConnector(
            channel,
            websocket,
            connection_id="sanic-register",
            register=register,
        )
        task = asyncio.create_task(connector.start())

        await websocket.incoming.put(
            json.dumps({"eventName": SUBSCRIBE_EVENT, "payload": {"channel": "orders"}})
        )
        await websocket.incoming.put(
            json.dumps(
                {
                    "eventName": "chat",
                    "payload": {"text": "hola"},
                    "headers": {"trace": "abc"},
                }
            )
        )
        await websocket.incoming.put(
            json.dumps({"eventName": "explode", "payload": {}})
        )
        await websocket.incoming.put(ConnectionError("closed"))
        await asyncio.wait_for(task, timeout=2.0)

        assert handled == [({"text": "hola"}, {"trace": "abc"})]
        assert channel._channels == {}
        assert [entry["eventName"] for entry in websocket.sent] == [
            NOTIFICATION_EVENT,
            "chat_ack",
            NOTIFICATION_EVENT,
        ]

        connected = NotificationEvent.from_dict(websocket.sent[0]["payload"])
        assert connected.type is NotificationType.STATUS
        assert connected.status is NotificationStatus.CONNECTED

        error = NotificationEvent.from_dict(websocket.sent[2]["payload"])
        assert error.type is NotificationType.STATUS
        assert error.status is NotificationStatus.ERROR
        assert "explode" in error.payload
        assert "boom from connector handler" in error.payload

    asyncio.run(scenario())


def test_notification_connector_isolates_connected_handler_error():
    async def scenario():
        channel = NotificationChannel()
        register = EventRegister()
        errors_seen: list[Any] = []

        @register.on_event("connected")
        async def user_connected(ctx):
            raise RuntimeError("boom from connected")

        @register.on_event("error")
        async def user_error(ctx):
            errors_seen.append(ctx.payload)
            raise RuntimeError("boom from error handler")

        @register.on_event("chat")
        async def user_chat(ctx):
            await ctx.connection.send("chat_ack", {"ok": True})

        websocket = FakeSanicWebSocket()
        connector = SanicNotificationConnector(
            channel,
            websocket,
            connection_id="sanic-connected-error",
            register=register,
        )
        task = asyncio.create_task(connector.start())

        for _ in range(100):
            if len(websocket.sent) >= 2:
                break
            await asyncio.sleep(0.01)

        assert len(websocket.sent) == 2
        connected = NotificationEvent.from_dict(websocket.sent[0]["payload"])
        assert connected.type is NotificationType.STATUS
        assert connected.status is NotificationStatus.CONNECTED
        error = NotificationEvent.from_dict(websocket.sent[1]["payload"])
        assert error.type is NotificationType.STATUS
        assert error.status is NotificationStatus.ERROR
        assert "connected" in error.payload
        assert "boom from connected" in error.payload
        assert errors_seen
        assert "boom from connected" in errors_seen[-1]
        assert not task.done()
        assert channel._connections.get("sanic-connected-error") is not None

        await websocket.incoming.put(
            json.dumps({"eventName": "chat", "payload": {"text": "hola"}})
        )
        for _ in range(100):
            if len(websocket.sent) >= 3:
                break
            await asyncio.sleep(0.01)
        assert websocket.sent[-1]["eventName"] == "chat_ack"

        await websocket.incoming.put(ConnectionError("closed"))
        await asyncio.wait_for(task, timeout=2.0)
        assert "sanic-connected-error" not in channel._connections
        assert channel._channels == {}

    asyncio.run(scenario())


def test_notification_connector_isolates_disconnected_handler_error():
    async def scenario():
        channel = NotificationChannel()
        register = EventRegister()
        events: list[str] = []

        @register.on_event("connected")
        async def user_connected(ctx):
            events.append("connected")

        @register.on_event("disconnected")
        async def user_disconnected(ctx):
            events.append("disconnected")
            raise RuntimeError("boom from disconnected")

        websocket = FakeSanicWebSocket()
        connector = SanicNotificationConnector(
            channel,
            websocket,
            connection_id="sanic-disconnected-error",
            register=register,
        )
        task = asyncio.create_task(connector.start())

        for _ in range(100):
            if websocket.sent:
                break
            await asyncio.sleep(0.01)

        assert events == ["connected"]
        assert "sanic-disconnected-error" in channel._connections

        await websocket.incoming.put(
            json.dumps(
                {"eventName": SUBSCRIBE_EVENT, "payload": {"channel": "orders"}}
            )
        )
        for _ in range(100):
            if channel._channels:
                break
            await asyncio.sleep(0.01)
        assert channel._channels == {"orders": {"sanic-disconnected-error"}}

        await websocket.incoming.put(ConnectionError("closed"))
        await asyncio.wait_for(task, timeout=2.0)

        assert events == ["connected", "disconnected"]
        assert "sanic-disconnected-error" not in channel._connections
        assert channel._channels == {}
        assert await channel.notify("orders", {"n": 1}) == 0
        assert await channel.notify("", {"n": 2}) == 0

    asyncio.run(scenario())


def test_start_event_stream_isolates_lifecycle_handler_errors():
    async def scenario():
        register = EventRegister()
        calls: list[str] = []

        @register.on_event("connected")
        async def connected(ctx):
            calls.append("connected")
            raise RuntimeError("connected failed")

        @register.on_event("error")
        async def error(ctx):
            calls.append("error")

        @register.on_event("disconnected")
        async def disconnected(ctx):
            calls.append("disconnected")
            raise RuntimeError("disconnected failed")

        class QueueAdapter(FakeAdapter):
            def __init__(self) -> None:
                super().__init__()
                self.incoming: asyncio.Queue[Any] = asyncio.Queue()

            async def recv_json(self) -> dict[str, Any]:
                item = await self.incoming.get()
                if isinstance(item, BaseException):
                    raise item
                return item

        adapter = QueueAdapter()
        connection = WebSocketConnection("conn-lifecycle", adapter)
        processor = EventProcessor(connection, EventCaller(register._event_book))
        task = asyncio.create_task(processor.start_event_stream())

        for _ in range(100):
            if "error" in calls:
                break
            await asyncio.sleep(0.01)
        assert calls[:2] == ["connected", "error"]
        assert not task.done()

        await adapter.incoming.put(RuntimeError("socket closed"))
        await asyncio.wait_for(task, timeout=2.0)
        assert calls[-1] == "disconnected"

    asyncio.run(scenario())


def test_replacing_connection_with_same_id_clears_old_subscriptions():
    async def scenario():
        channel = NotificationChannel()
        old_adapter = FakeAdapter()
        old_connection = WebSocketConnection("shared-id", old_adapter)
        other_adapter = FakeAdapter()
        other_connection = WebSocketConnection("other", other_adapter)
        channel.add_connection(old_connection)
        channel.add_connection(other_connection)
        channel.subscribe(old_connection, "orders")
        channel.subscribe(old_connection, "alerts")
        channel.subscribe(other_connection, "alerts")

        new_adapter = FakeAdapter()
        new_connection = WebSocketConnection("shared-id", new_adapter)
        channel.add_connection(new_connection)

        assert channel._connections["shared-id"] is new_connection
        assert channel._channels == {"alerts": {"other"}}

        # Old subscriptions are not inherited by the new connection.
        assert await channel.notify("orders", {"n": 1}) == 0
        assert old_adapter.sent == []
        assert new_adapter.sent == []

        # Removing the replaced connection instance is a no-op.
        channel.remove_connection(old_connection)
        assert channel._connections["shared-id"] is new_connection
        assert channel._channels == {"alerts": {"other"}}

        # The new connection can subscribe and receive notifications.
        channel.subscribe(new_connection, "orders")
        assert await channel.notify("orders", {"n": 2}) == 1
        assert old_adapter.sent == []
        message = NotificationEvent.from_dict(new_adapter.sent[-1][1])
        assert message.payload == {"n": 2}

        # Late subscribe/unsubscribe from the stale connection is ignored.
        channel.subscribe(old_connection, "stale")
        channel.unsubscribe(old_connection, "orders")
        assert channel._channels == {
            "orders": {"shared-id"},
            "alerts": {"other"},
        }

        # A delayed cleanup of the old connection still keeps the new one.
        channel.remove_connection(old_connection)
        assert await channel.notify("orders", {"n": 3}) == 1
        assert len(new_adapter.sent) == 2
        assert old_adapter.sent == []

        # Removing the current connection cleans up its subscriptions and
        # preserves channels with remaining subscribers.
        channel.remove_connection(new_connection)
        assert "shared-id" not in channel._connections
        assert channel._channels == {"alerts": {"other"}}
        assert await channel.notify("orders", {"n": 4}) == 0
        assert await channel.notify("", {"n": 5}) == 1
        assert len(other_adapter.sent) == 1

    asyncio.run(scenario())


def test_add_same_connection_instance_preserves_subscriptions():
    async def scenario():
        channel = NotificationChannel()
        connection = WebSocketConnection("conn-1", FakeAdapter())
        channel.add_connection(connection)
        channel.subscribe(connection, "orders")

        channel.add_connection(connection)
        assert channel._channels == {"orders": {"conn-1"}}
        assert await channel.notify("orders", {"n": 1}) == 1

    asyncio.run(scenario())
