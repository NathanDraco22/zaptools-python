import asyncio
import enum
from typing import Any

from .core.events import EventBook, EventContext, EventRegister
from .core.websocket_connection import WebSocketConnection
from .zap_logger import zap_logger

ALL_CHANNEL = "*all*"
NOTIFICATION_EVENT = "__zap_notification"
SUBSCRIBE_EVENT = "__zap_subscribe"
UNSUBSCRIBE_EVENT = "__zap_unsubscribe"


class NotificationType(enum.StrEnum):
    STATUS = "status"
    MESSAGE = "message"


class NotificationStatus(enum.StrEnum):
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    ERROR = "error"


def normalize_channel(channel: str | None) -> str:
    if channel is None:
        return ALL_CHANNEL
    normalized = channel.strip()
    return normalized or ALL_CHANNEL


class NotificationEvent:
    def __init__(
        self,
        type: NotificationType,
        status: NotificationStatus | None = None,
        payload: Any = None,
        headers: dict[str, Any] | None = None,
        channel: str | None = None,
    ) -> None:
        self.type = type
        self.status = status
        self.payload = payload
        self.headers = headers if headers is not None else {}
        self.channel = channel

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type.value,
            "status": self.status.value if self.status is not None else None,
            "channel": self.channel,
            "payload": self.payload,
            "headers": self.headers,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NotificationEvent":
        try:
            event_type = NotificationType(data.get("type"))
        except ValueError as exc:
            raise ValueError(
                f"Invalid notification type: {data.get('type')!r}"
            ) from exc

        status_raw = data.get("status")
        status: NotificationStatus | None = None
        if status_raw is not None:
            try:
                status = NotificationStatus(status_raw)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid notification status: {status_raw!r}"
                ) from exc

        headers = data.get("headers")
        if not isinstance(headers, dict):
            headers = {}

        return cls(
            type=event_type,
            status=status,
            payload=data.get("payload"),
            headers=headers,
            channel=data.get("channel"),
        )


class NotificationChannel:
    """
    Server-side notification hub.

    Connections are registered automatically by the notification connectors.
    Every connection receives "*all*" notifications; concrete channels are
    created dynamically when a connection subscribes to them.
    """

    def __init__(self) -> None:
        self._connections: dict[str, WebSocketConnection] = {}
        self._channels: dict[str, set[str]] = {}
        self._event_book = EventBook()
        self._register = EventRegister(self._event_book)
        self._register.on_event("connected")(self._on_connected)
        self._register.on_event("error")(self._on_error)
        self._register.on_event(SUBSCRIBE_EVENT)(self._on_subscribe)
        self._register.on_event(UNSUBSCRIBE_EVENT)(self._on_unsubscribe)

    @property
    def event_book(self) -> EventBook:
        return self._event_book

    def _clear_subscriptions(self, connection_id: str) -> None:
        empty_channels: list[str] = []
        for name, connection_ids in self._channels.items():
            connection_ids.discard(connection_id)
            if not connection_ids:
                empty_channels.append(name)
        for name in empty_channels:
            self._channels.pop(name, None)

    def add_connection(self, connection: WebSocketConnection) -> None:
        previous = self._connections.get(connection.id)
        if previous is not None and previous is not connection:
            self._clear_subscriptions(connection.id)
        self._connections[connection.id] = connection

    def remove_connection(self, connection: WebSocketConnection) -> None:
        if self._connections.get(connection.id) is not connection:
            return
        self._connections.pop(connection.id, None)
        self._clear_subscriptions(connection.id)

    def subscribe(
        self, connection: WebSocketConnection, channel: str | None
    ) -> None:
        normalized = normalize_channel(channel)
        if normalized == ALL_CHANNEL:
            return
        registered = self._connections.get(connection.id)
        if registered is None:
            self.add_connection(connection)
        elif registered is not connection:
            return
        self._channels.setdefault(normalized, set()).add(connection.id)

    def unsubscribe(
        self, connection: WebSocketConnection, channel: str | None
    ) -> None:
        normalized = normalize_channel(channel)
        if normalized == ALL_CHANNEL:
            return
        registered = self._connections.get(connection.id)
        if registered is not None and registered is not connection:
            return
        connection_ids = self._channels.get(normalized)
        if connection_ids is None:
            return
        connection_ids.discard(connection.id)
        if not connection_ids:
            self._channels.pop(normalized, None)

    async def notify(
        self,
        channel: str | None = "",
        payload: Any = None,
        headers: dict[str, Any] | None = None,
    ) -> int:
        normalized = normalize_channel(channel)
        if normalized == ALL_CHANNEL:
            targets = list(self._connections.values())
        else:
            connection_ids = self._channels.get(normalized)
            if not connection_ids:
                return 0
            targets = [
                self._connections[connection_id]
                for connection_id in connection_ids
                if connection_id in self._connections
            ]
        if not targets:
            return 0

        notification = NotificationEvent(
            type=NotificationType.MESSAGE,
            payload=payload,
            headers=headers if headers is not None else {},
            channel=normalized,
        )
        results = await asyncio.gather(
            *(
                self._send_notification(connection, notification)
                for connection in targets
            )
        )
        return sum(1 for sent in results if sent)

    async def _send_notification(
        self,
        connection: WebSocketConnection,
        notification: NotificationEvent,
    ) -> bool:
        try:
            await connection.send(NOTIFICATION_EVENT, notification.to_dict())
            return True
        except Exception:
            zap_logger.error(
                f"Error sending notification to connection: {connection.id}"
            )
            return False

    @staticmethod
    def _extract_channel(payload: Any) -> str:
        if isinstance(payload, dict):
            channel = payload.get("channel", "")
        elif isinstance(payload, str):
            channel = payload
        else:
            channel = ""
        if not isinstance(channel, str):
            channel = ""
        return normalize_channel(channel)

    async def _on_connected(self, ctx: EventContext) -> None:
        notification = NotificationEvent(
            type=NotificationType.STATUS,
            status=NotificationStatus.CONNECTED,
        )
        await self._send_notification(ctx.connection, notification)

    async def _on_error(self, ctx: EventContext) -> None:
        notification = NotificationEvent(
            type=NotificationType.STATUS,
            status=NotificationStatus.ERROR,
            payload=ctx.payload,
        )
        await self._send_notification(ctx.connection, notification)

    async def _on_subscribe(self, ctx: EventContext) -> None:
        channel = self._extract_channel(ctx.payload)
        self.subscribe(ctx.connection, channel)

    async def _on_unsubscribe(self, ctx: EventContext) -> None:
        channel = self._extract_channel(ctx.payload)
        self.unsubscribe(ctx.connection, channel)
