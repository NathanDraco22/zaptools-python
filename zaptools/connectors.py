from typing import Any
from .core import (
    EventRegister,
    EventCaller,
    EventContext,
    IDController,
    WebSocketConnection,
    EventProcessor,
)
from .adapters import FastApiAdapter, SanicAdapter
from .notifications import (
    NotificationChannel,
    SUBSCRIBE_EVENT,
    UNSUBSCRIBE_EVENT,
)


class _NotificationEventCaller(EventCaller):
    def __init__(
        self,
        channel: NotificationChannel,
        register: EventRegister | None = None,
    ) -> None:
        super().__init__(channel.event_book)
        self._user_caller = (
            EventCaller(register._event_book) if register is not None else None
        )

    async def trigger_event(self, ctx: EventContext) -> None:
        if ctx.event_name in (SUBSCRIBE_EVENT, UNSUBSCRIBE_EVENT):
            await super().trigger_event(ctx)
            return

        await super().trigger_event(ctx)
        if self._user_caller is not None:
            await self._user_caller.trigger_event(ctx)


class FastApiConnector:
    def __init__(
        self,
        register: EventRegister,
        websocket: Any,
        connection_id: str | None = None,
    ):
        """
        Initializes a FastApiConnector instance.

        Args:
            register (EventRegister): The event register for managing events.
            websocket (Any): The websocket connection instance.
            connection_id (str | None, optional): The unique identifier for the connection. Will be generated if not provided.
        """

        self.register = register
        self.websocket = websocket
        self._connection_id = connection_id

    async def start(self) -> None:
        fastapi_adapter = FastApiAdapter(self.websocket)
        event_caller = EventCaller(self.register._event_book)
        id_controller = IDController()

        await fastapi_adapter.start_connection()

        current_id = id_controller.eval(self._connection_id)
        ws_connection = WebSocketConnection(current_id, fastapi_adapter)
        event_processor = EventProcessor(ws_connection, event_caller)

        await event_processor.start_event_stream()


class SanicConnector:
    def __init__(
        self,
        register: EventRegister,
        websocket: Any,
        connection_id: str | None = None,
    ):
        """
        Initializes a SanicConnector instance.

        Args:
            register (EventRegister): The event register for managing events.
            websocket (Any): The websocket connection instance.
            connection_id (str | None, optional): The unique identifier for the connection. Will be generated if not provided.
        """
        self.register = register
        self.websocket = websocket
        self.connection_id = connection_id

    async def start(self) -> None:
        sanic_adapter = SanicAdapter(self.websocket)
        event_caller = EventCaller(self.register._event_book)
        id_controller = IDController()

        await sanic_adapter.start_connection()

        current_id = id_controller.eval(self.connection_id)
        ws_connection = WebSocketConnection(current_id, sanic_adapter)
        event_processor = EventProcessor(ws_connection, event_caller)

        await event_processor.start_event_stream()


class FastApiNotificationConnector:
    def __init__(
        self,
        channel: NotificationChannel,
        websocket: Any,
        connection_id: str | None = None,
        register: EventRegister | None = None,
    ):
        """
        Initializes a FastApiNotificationConnector instance.

        Args:
            channel (NotificationChannel): The notification channel for managing subscriptions and notifications.
            websocket (Any): The websocket connection instance.
            connection_id (str | None, optional): The unique identifier for the connection. Will be generated if not provided.
            register (EventRegister | None, optional): Optional event register for handling normal events sent over the notification connection.
        """
        self.channel = channel
        self.websocket = websocket
        self._connection_id = connection_id
        self.register = register

    async def start(self) -> None:
        fastapi_adapter = FastApiAdapter(self.websocket)
        event_caller = _NotificationEventCaller(self.channel, self.register)
        id_controller = IDController()

        await fastapi_adapter.start_connection()

        current_id = id_controller.eval(self._connection_id)
        ws_connection = WebSocketConnection(current_id, fastapi_adapter)
        self.channel.add_connection(ws_connection)
        event_processor = EventProcessor(ws_connection, event_caller)

        try:
            await event_processor.start_event_stream()
        finally:
            self.channel.remove_connection(ws_connection)


class SanicNotificationConnector:
    def __init__(
        self,
        channel: NotificationChannel,
        websocket: Any,
        connection_id: str | None = None,
        register: EventRegister | None = None,
    ):
        """
        Initializes a SanicNotificationConnector instance.

        Args:
            channel (NotificationChannel): The notification channel for managing subscriptions and notifications.
            websocket (Any): The websocket connection instance.
            connection_id (str | None, optional): The unique identifier for the connection. Will be generated if not provided.
            register (EventRegister | None, optional): Optional event register for handling normal events sent over the notification connection.
        """
        self.channel = channel
        self.websocket = websocket
        self._connection_id = connection_id
        self.register = register

    async def start(self) -> None:
        sanic_adapter = SanicAdapter(self.websocket)
        event_caller = _NotificationEventCaller(self.channel, self.register)
        id_controller = IDController()

        await sanic_adapter.start_connection()

        current_id = id_controller.eval(self._connection_id)
        ws_connection = WebSocketConnection(current_id, sanic_adapter)
        self.channel.add_connection(ws_connection)
        event_processor = EventProcessor(ws_connection, event_caller)

        try:
            await event_processor.start_event_stream()
        finally:
            self.channel.remove_connection(ws_connection)
