"""WebSockets: the user channel handshake, ping/pong, and exactly-once delivery
of server pushes (the «Стан системи» report checks the same in the browser)."""

import json
from typing import cast

import jwt
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocket

from grunt.api.v1.ws import AUTH_SUBPROTOCOL, manager
from grunt.config import settings
from grunt.main import app
from tests.support import my_id


def _token(sub: str) -> str:
    # A real session access token carries typ="access"; a challenge token does
    # not, and authenticate_ws rejects anything that isn't an access token.
    from grunt.auth.service import ACCESS_TOKEN_TYPE

    return jwt.encode(
        {"typ": ACCESS_TOKEN_TYPE, "sub": sub, "uid": sub},
        settings.secret_key,
        algorithm=settings.algorithm,
    )


@pytest.fixture
def active(monkeypatch):
    """The channel checks the token's user is still active
    (``tests/security/test_ws_authz.py``); here the protocol is under test."""
    from grunt.api.v1 import ws

    state = {"active": True}

    async def _active(_websocket, _user_id):
        return state["active"]

    monkeypatch.setattr(ws, "_ws_user_active", _active)
    return state


def test_user_channel_ping_pong(active):
    with TestClient(app).websocket_connect(
        "/api/v1/ws/user", subprotocols=[AUTH_SUBPROTOCOL, _token("a@x.com")]
    ) as ws:
        assert ws.accepted_subprotocol == AUTH_SUBPROTOCOL  # the token is not echoed back
        ws.send_text(json.dumps({"action": "ping"}))
        assert ws.receive_json() == {"event": "pong"}


def test_user_channel_refuses_an_inactive_user(active):
    from starlette.websockets import WebSocketDisconnect

    active["active"] = False
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        TestClient(app).websocket_connect(
            "/api/v1/ws/user", subprotocols=[AUTH_SUBPROTOCOL, _token("a@x.com")]
        ) as ws,
    ):
        ws.receive_text()
    assert exc.value.code == 4001


@pytest.mark.parametrize("subprotocols", [None, [AUTH_SUBPROTOCOL, "forged"]])
def test_user_channel_rejects_missing_or_bad_token(subprotocols):
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect) as exc,
        TestClient(app).websocket_connect("/api/v1/ws/user", subprotocols=subprotocols) as ws,
    ):
        ws.receive_text()
    assert exc.value.code == 4001


def test_query_token_is_ignored():
    """``?token=`` leaked the JWT into access logs - it no longer authenticates."""
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect),
        TestClient(app).websocket_connect(f"/api/v1/ws/user?token={_token('a@x.com')}") as ws,
    ):
        ws.receive_text()


class _FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def accept(self, subprotocol: str | None = None) -> None:
        return None

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


@pytest.fixture
def user_socket():
    ws = cast(WebSocket, _FakeSocket())
    channel = "user:admin@grunt.example.com"
    manager._connections.setdefault(channel, []).append(ws)
    yield ws
    manager.disconnect(ws, channel)


@pytest.mark.asyncio
async def test_ws_echo_arrives_exactly_once(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "redis_url", None)
    # The user's channel is named by their User id.
    fake = _FakeSocket()
    user_socket = cast(WebSocket, fake)
    channel = f"user:{await my_id(client, auth_headers)}"
    manager._connections.setdefault(channel, []).append(user_socket)
    r = await client.post(
        "/api/v1/method/grunt.monitoring.health.ws_echo",
        json={"nonce": "n1"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    manager.disconnect(user_socket, channel)
    assert fake.sent == [{"event": "health_echo", "data": {"nonce": "n1"}}]


@pytest.mark.asyncio
async def test_published_via_redis_is_not_also_sent_locally(user_socket, monkeypatch):
    """With Redis the listener relays to this process's sockets too — sending
    locally as well used to deliver every message twice."""
    published = []

    async def fake_publish(channel, message):
        published.append(channel)
        return True

    monkeypatch.setattr(manager, "_redis_publish", fake_publish)
    await manager.send_to_user("admin@grunt.example.com", {"event": "x"})
    await manager.broadcast("user:admin@grunt.example.com", "y", {})
    assert published == ["user:admin@grunt.example.com"] * 2
    assert user_socket.sent == []


@pytest.mark.asyncio
async def test_failed_redis_publish_falls_back_to_local(user_socket, monkeypatch):
    async def failed_publish(channel, message):
        return False

    monkeypatch.setattr(manager, "_redis_publish", failed_publish)
    await manager.send_to_user("admin@grunt.example.com", {"event": "x"})
    assert user_socket.sent == [{"event": "x"}]


@pytest.mark.asyncio
async def test_manager_subscribe_adds_extra_channel_once():
    from grunt.api.v1.ws import ConnectionManager

    class _WS:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def send_text(self, text: str) -> None:
            self.sent.append(text)

    mgr = ConnectionManager()
    ws = _WS()
    await mgr.subscribe(ws, "room:a")  # type: ignore[arg-type]
    await mgr.subscribe(ws, "room:a")  # type: ignore[arg-type]
    await mgr.subscribe(ws, "room:b")  # type: ignore[arg-type]
    await mgr._send("room:a", "hi")
    await mgr._send("room:b", "yo")
    assert ws.sent == ["hi", "yo"]
    mgr.disconnect(ws, "room:a")  # type: ignore[arg-type]
    await mgr._send("room:a", "gone")
    assert ws.sent == ["hi", "yo"]
