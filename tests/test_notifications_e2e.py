import asyncio
import json
from typing import Any

import pytest
from websockets.asyncio.client import connect

from zaptools.client import ZapNotificationClient
from zaptools.notifications import (
    ALL_CHANNEL,
    NotificationEvent,
    NotificationStatus,
    NotificationType,
)

NORMAL_WS = "ws://localhost:8000/"
NOTIFICATION_WS = "ws://localhost:8000/notifications"


async def _next(stream: Any) -> NotificationEvent:
    return await asyncio.wait_for(stream.__anext__(), timeout=2.0)


async def _trigger_notification(
    channel: str,
    payload: Any = None,
    headers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    async with connect(NORMAL_WS) as ws:
        await ws.send(
            json.dumps(
                {
                    "eventName": "notify",
                    "payload": {
                        "channel": channel,
                        "payload": payload,
                        "headers": headers,
                    },
                }
            )
        )
        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
            data = json.loads(raw)
            if data.get("eventName") == "notify_ack":
                return data["payload"]


async def _notify_until_delivered(
    channel: str,
    payload: Any,
    headers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    for _ in range(100):
        ack = await _trigger_notification(channel, payload, headers)
        if ack["delivered"] > 0:
            return ack
        await asyncio.sleep(0.02)
    raise AssertionError(f"notification on channel {channel!r} was not delivered")


async def _scenario() -> None:
    client = ZapNotificationClient()
    await client.connect(f"{NOTIFICATION_WS}?id=e2e-notification-client")
    stream = client.notifications()

    connected = await _next(stream)
    assert connected.type is NotificationType.STATUS
    assert connected.status is NotificationStatus.CONNECTED

    # The default "*all*" channel reaches the connection without subscribing.
    ack = await _trigger_notification("", {"message": "hello all"})
    assert ack["delivered"] == 1
    broadcast = await _next(stream)
    assert broadcast.type is NotificationType.MESSAGE
    assert broadcast.channel == ALL_CHANNEL
    assert broadcast.payload == {"message": "hello all"}

    # Notifying an unknown channel does nothing.
    ack = await _trigger_notification("missing-channel", {"n": 0})
    assert ack["delivered"] == 0

    # Subscribe to concrete channels.
    await client.subscribe("orders")
    await client.subscribe("alerts")

    await _notify_until_delivered("orders", {"n": 1}, {"source": "test"})
    order = await _next(stream)
    assert order.type is NotificationType.MESSAGE
    assert order.channel == "orders"
    assert order.payload == {"n": 1}
    assert order.headers == {"source": "test"}

    await _notify_until_delivered("alerts", {"n": 2})
    alert = await _next(stream)
    assert alert.channel == "alerts"
    assert alert.payload == {"n": 2}

    # "*all*" still arrives while subscribed to concrete channels.
    ack = await _trigger_notification(ALL_CHANNEL, {"n": 3})
    assert ack["delivered"] == 1
    still_all = await _next(stream)
    assert still_all.channel == ALL_CHANNEL
    assert still_all.payload == {"n": 3}

    # Unsubscribe from "orders".
    await client.unsubscribe("orders")
    for attempt in range(100):
        ack = await _trigger_notification("orders", {"n": attempt})
        if ack["delivered"] == 0:
            break
        # While unsubscribe is being processed, a message may still arrive.
        pending = await _next(stream)
        assert pending.channel == "orders"
        await asyncio.sleep(0.02)
    else:
        raise AssertionError("unsubscribe from orders was not processed")

    await _notify_until_delivered("alerts", {"n": 4})
    alert_after = await _next(stream)
    assert alert_after.channel == "alerts"
    assert alert_after.payload == {"n": 4}

    # The client synthesizes the disconnected status when the socket closes.
    await client.close()
    disconnected = await _next(stream)
    assert disconnected.type is NotificationType.STATUS
    assert disconnected.status is NotificationStatus.DISCONNECTED
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()


def test_notifications_e2e():
    asyncio.run(_scenario())


async def _events_scenario() -> None:
    client = ZapNotificationClient()
    await client.connect(f"{NOTIFICATION_WS}?id=e2e-notification-events-client")
    stream = client.notifications()

    connected = await _next(stream)
    assert connected.type is NotificationType.STATUS
    assert connected.status is NotificationStatus.CONNECTED

    await client.subscribe("chat_reply")
    await client.send("chat", {"text": "hola"}, {"trace": "abc"})

    reply = await _next(stream)
    assert reply.type is NotificationType.MESSAGE
    assert reply.channel == "chat_reply"
    assert reply.payload == {"echo": {"text": "hola"}}
    assert reply.headers == {"trace": "abc"}

    await client.send("explode", {})
    error = await _next(stream)
    assert error.type is NotificationType.STATUS
    assert error.status is NotificationStatus.ERROR
    assert "explode" in error.payload
    assert "boom from explode" in error.payload

    await client.close()
    disconnected = await _next(stream)
    assert disconnected.type is NotificationType.STATUS
    assert disconnected.status is NotificationStatus.DISCONNECTED
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()


def test_notification_events_e2e():
    asyncio.run(_events_scenario())


async def _lifecycle_error_scenario() -> None:
    client = ZapNotificationClient()
    await client.connect(f"{NOTIFICATION_WS}?id=e2e-notification-lifecycle-error")
    stream = client.notifications()

    connected = await _next(stream)
    assert connected.type is NotificationType.STATUS
    assert connected.status is NotificationStatus.CONNECTED

    error = await _next(stream)
    assert error.type is NotificationType.STATUS
    assert error.status is NotificationStatus.ERROR
    assert "connected" in error.payload
    assert "boom from connected" in error.payload

    # The connection remains usable after the lifecycle handler failure.
    await client.subscribe("chat_reply")
    await client.send("chat", {"text": "hola"})
    reply = await _next(stream)
    assert reply.type is NotificationType.MESSAGE
    assert reply.channel == "chat_reply"
    assert reply.payload == {"echo": {"text": "hola"}}

    await client.close()
    disconnected = await _next(stream)
    assert disconnected.type is NotificationType.STATUS
    assert disconnected.status is NotificationStatus.DISCONNECTED
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()


def test_notification_lifecycle_handler_errors_e2e():
    asyncio.run(_lifecycle_error_scenario())


async def _reconnect_scenario() -> None:
    client1 = ZapNotificationClient()
    await client1.connect(f"{NOTIFICATION_WS}?id=e2e-notification-reconnect")
    stream1 = client1.notifications()

    connected1 = await _next(stream1)
    assert connected1.type is NotificationType.STATUS
    assert connected1.status is NotificationStatus.CONNECTED

    await client1.subscribe("orders")
    await _notify_until_delivered("orders", {"n": 1})
    message1 = await _next(stream1)
    assert message1.channel == "orders"
    assert message1.payload == {"n": 1}

    # A new connection reuses the same id while the old socket is still open.
    client2 = ZapNotificationClient()
    await client2.connect(f"{NOTIFICATION_WS}?id=e2e-notification-reconnect")
    stream2 = client2.notifications()

    connected2 = await _next(stream2)
    assert connected2.type is NotificationType.STATUS
    assert connected2.status is NotificationStatus.CONNECTED

    # The new connection does not inherit the old subscriptions.
    ack = await _trigger_notification("orders", {"n": 2})
    assert ack["delivered"] == 0

    await client1.close()
    await stream1.aclose()
    await asyncio.sleep(0.2)

    # Cleanup of the old socket must not remove the replacement connection.
    ack = await _trigger_notification("", {"n": 3})
    assert ack["delivered"] == 1
    broadcast = await _next(stream2)
    assert broadcast.type is NotificationType.MESSAGE
    assert broadcast.channel == ALL_CHANNEL
    assert broadcast.payload == {"n": 3}

    await client2.subscribe("orders")
    await _notify_until_delivered("orders", {"n": 4})
    message2 = await _next(stream2)
    assert message2.channel == "orders"
    assert message2.payload == {"n": 4}

    await client2.close()
    disconnected2 = await _next(stream2)
    assert disconnected2.type is NotificationType.STATUS
    assert disconnected2.status is NotificationStatus.DISCONNECTED
    with pytest.raises(StopAsyncIteration):
        await stream2.__anext__()


def test_notification_reconnect_same_id_e2e():
    asyncio.run(_reconnect_scenario())
