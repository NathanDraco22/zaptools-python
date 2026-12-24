## 0.7.0
- Added `ZapNotificationClient.send(event_name, payload, headers=None)` to send normal Zaptools events over the notification connection.
- Added optional `register: EventRegister | None` parameter to `FastApiNotificationConnector` and `SanicNotificationConnector` to handle normal events sent by notification clients.
- Normal events are routed to both the internal notification channel event book and the optional user register, while reserved subscription events stay internal.
- Added `STATUS error` notification when a user event handler fails.
- Isolated `connected`/`disconnected` handler errors so lifecycle failures are logged/reported without breaking the connection or skipping connector cleanup.
- Protected notification channel connections when a connection id is reused: stale cleanup is a no-op and replaced connections do not inherit old subscriptions.

## 0.6.0
- __BREAKING CHANGE:__ Minimum supported Python version is now 3.12.
- __BREAKING CHANGE:__ Updated minimum dependencies: `rich>=15.0.0`, `websockets>=17.4`, `fastapi[standard]>=0.168.4`, `pytest>=9.2.0`.
- Added CI workflow with tests for Python 3.12, 3.13, 3.14 and 3.15.
- Added notification channels: `NotificationChannel`, `NotificationEvent`, `FastApiNotificationConnector`, `SanicNotificationConnector` and `ZapNotificationClient`.
- Fixed websocket test client deprecation warnings.

## 0.5.2
- Added metadata to `pyproject.toml`

## 0.5.1
- Added `None` validation to Headers
- Updated Changelog file


## 0.5.0
- Added `ConnectionRouter` class
- Refactor: Change project structure
- __BREAKING CHANGE:__ Empty header is not includes into json data.
```json
{
    "eventName": "empty-event",
    "payload": null
}
```

## 0.4.6
- Added github action

## 0.4.4
- Added py.typed file
- Fixed: event stream gets blocked

## 0.3.0
- Added support to python Client