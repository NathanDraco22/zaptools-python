from fastapi import FastAPI, WebSocket
from typing import Any
from zaptools import EventRegister, EventContext, NotificationChannel
from zaptools.connectors import FastApiConnector, FastApiNotificationConnector

app: FastAPI = FastAPI()
reg: EventRegister = EventRegister()
notifications = NotificationChannel()
notification_register: EventRegister = EventRegister()


@reg.on_event("connected")
async def connected_trigger(ctx: EventContext):
    await ctx.connection.send(
        "connected",
        {"event": "LIVE"},
        {"myHeader": "I'm a header"},
    )


@reg.on_event("disconnected")
async def disconnected_trigger(ctx: EventContext):
    print(f"connection left -> {ctx.connection.id}")


@reg.on_event("error")
async def error_trigger(ctx: EventContext):
    print(ctx.payload)
    await ctx.connection.send(event_name="remote_error", payload={})


@reg.on_event("header")
async def headers(ctx: EventContext):
    test_header = ""
    if ctx.headers:
        test_header = ctx.headers["clientHeader"]

    await ctx.connection.send(
        "headerTest",
        {"isOk": test_header == "client"},
        {"test": "headerTest"},
    )


@reg.on_event("event1")
async def event1_triger(ctx: EventContext):
    await ctx.connection.send("event1_completed", {"event": "HELLO FROM SERVER"})


@reg.on_event("event2")
async def event2_triger(ctx: EventContext):
    await ctx.connection.send("event2_completed", {"event": "HELLO FROM SERVER 2"})


@reg.on_event("exit")
async def exit_event(ctx: EventContext):
    await ctx.connection.close()


@reg.on_event("hb")
async def hello_and_bye(ctx: EventContext):
    conn = ctx.connection
    await conn.send("h", {"event": "h event"})
    await conn.close()


@reg.on_event("error-case")
async def test_error(ctx: EventContext):
    print("===============================")
    algo = {}
    algo["fake_key"]
    print("exit error-case")


@reg.on_event("empty-event")
async def empty_header(ctx: EventContext):
    await ctx.connection.send("empty-event", None)


@app.websocket("/")
async def websocket_endpoint(ws: WebSocket):
    conn = FastApiConnector(register=reg, websocket=ws)
    await conn.start()


@reg.on_event("notify")
async def notify_event(ctx: EventContext):
    data: dict[str, Any] = ctx.payload if isinstance(ctx.payload, dict) else {}
    headers = data.get("headers")
    if not isinstance(headers, dict):
        headers = None
    delivered = await notifications.notify(
        data.get("channel", ""),
        data.get("payload"),
        headers,
    )
    await ctx.connection.send("notify_ack", {"delivered": delivered})


@notification_register.on_event("chat")
async def notification_chat(ctx: EventContext):
    await notifications.notify(
        "chat_reply",
        {"echo": ctx.payload},
        headers=ctx.headers,
    )


@notification_register.on_event("explode")
async def notification_explode(ctx: EventContext):
    raise RuntimeError("boom from explode")


@notification_register.on_event("connected")
async def notification_connected(ctx: EventContext):
    if ctx.connection.id == "e2e-notification-lifecycle-error":
        raise RuntimeError("boom from connected")


@notification_register.on_event("disconnected")
async def notification_disconnected(ctx: EventContext):
    if ctx.connection.id == "e2e-notification-lifecycle-error":
        raise RuntimeError("boom from disconnected")


@app.websocket("/notifications")
async def notifications_endpoint(ws: WebSocket):
    connector = FastApiNotificationConnector(
        channel=notifications,
        websocket=ws,
        connection_id=ws.query_params.get("id"),
        register=notification_register,
    )
    await connector.start()
