"""WebSocket endpoints for real-time document updates and user notifications."""

import asyncio
import json
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from grunt.auth.current import user_context
from grunt.cache.bus import SENDER
from grunt.log import log
from grunt.metadata.registry import doctype_registry
lazy from grunt.auth.doctypes.UserSession.user_session import client_ip
lazy from grunt.auth.users import get_user_by_id
lazy from grunt.local import _site_ctx
lazy from grunt.permissions.rbac import permission_checker
lazy from grunt.site.manager import site_manager
lazy from grunt.utils.redis import shared

router = APIRouter()

_PRESENCE_KEY = "grunt:presence:"
# Heartbeat of a web process with presence entries; its entries die with it.
_ALIVE_KEY = "grunt:ws-alive:"
_ALIVE_TTL = 30


def _text(value: str | bytes) -> str:
    return value.decode() if isinstance(value, bytes) else value


# The browser WebSocket API can't set headers, so the client offers the JWT as
# the second subprotocol: ``Sec-WebSocket-Protocol: grunt.auth, <jwt>``. Unlike
# a ``?token=`` query param it never ends up in access logs. The server answers
# with ``grunt.auth`` only - the token is not echoed back.
AUTH_SUBPROTOCOL = "grunt.auth"


class ConnectionManager:
    """Manages WebSocket connections with optional Redis Pub/Sub fan-out.

    When Redis is configured, every ``broadcast`` / ``send_to_user`` call
    publishes to a Redis channel so that all worker instances can relay
    the message to their locally-connected clients.

    Channel naming:
      ``grunt:ws:<channel>``  ->  delivered to all connections on that channel

    Presence (who has a document open) lives in a Redis hash per channel, one
    field per connection, so every web worker lists the viewers of all of
    them; entries of a process whose heartbeat expired (it crashed) are
    dropped when the list is read. Field locks are per connection here, and
    their lock/unlock events go through Redis like any other message. Without
    Redis both are in-process.
    """

    def __init__(self) -> None:
        self._connections: dict[str, list[WebSocket]] = {}
        # channel -> {ws_id: user_info}
        self._presence: dict[str, dict[int, dict[str, str]]] = {}
        # channel -> {fieldname: user_info}
        self._field_locks: dict[str, dict[str, dict[str, str]]] = {}
        # Strong reference: asyncio keeps only weak ones, so an unreferenced
        # listener task can be garbage-collected mid-flight - realtime then
        # silently stops relaying.
        self._redis_listener_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None

    def _total_connections(self) -> int:
        return sum(len(v) for v in self._connections.values())

    async def connect(self, ws: WebSocket, channel: str, subprotocol: str | None = None) -> None:
        await ws.accept(subprotocol=subprotocol)
        await self.subscribe(ws, channel)
        log.debug("ws.connect", channel=channel, ip=client_ip(ws), total=self._total_connections())

    async def subscribe(self, ws: WebSocket, channel: str) -> None:
        """Add an already-accepted connection to one more *channel*.

        One socket can then follow several channels (an app multiplexing its
        own rooms); ``disconnect(ws, channel)`` drops just that one.
        """
        conns = self._connections.setdefault(channel, [])
        if ws not in conns:
            conns.append(ws)
        await self.ensure_redis_listener()

    def disconnect(self, ws: WebSocket, channel: str) -> None:
        conns = self._connections.get(channel, [])
        if ws in conns:
            conns.remove(ws)

    async def _send(self, channel: str, message: str) -> None:
        """Send a message to all connections on a channel, removing dead ones."""
        dead: list[WebSocket] = []
        for ws in list(self._connections.get(channel, [])):
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, channel)

    # Redis helpers

    async def _redis_publish(self, channel: str, message: str) -> bool:
        """Publish a message to a Redis channel (best-effort); True if published."""
        r = shared.get()
        if r is None:
            return False
        try:
            await r.publish(f"grunt:ws:{channel}", message)
            return True
        except Exception as exc:
            shared.failed("ws.redis_publish_failed", exc)
            return False

    async def _deliver(self, channel: str, message: str) -> None:
        """Deliver to every process's clients on *channel*, exactly once.

        With Redis, publishing is enough: every web process - this one too -
        relays it to its own connections from the listener. Sending locally as
        well delivered each message twice. Without Redis (or if the publish
        failed) only this process's connections can be reached.
        """
        if not await self._redis_publish(channel, message):
            await self._send(channel, message)

    @property
    def redis_listener_alive(self) -> bool:
        task = self._redis_listener_task
        return task is not None and not task.done()

    async def ensure_redis_listener(self) -> None:
        """Start the Redis subscriber background task (once per process;
        again if it ever stopped)."""
        if self.redis_listener_alive:
            return
        try:
            from grunt.config import settings

            if not settings.redis_url:
                return
            self._redis_listener_task = asyncio.create_task(self._redis_listener_loop())
        except Exception:
            log.exception("suppressed_error")

    async def _redis_listener_loop(self) -> None:
        """Subscribe to grunt:ws:* and relay messages to local connections."""
        while True:
            try:
                from grunt.utils.redis import connect

                r = connect()
                pubsub = r.pubsub()
                await pubsub.psubscribe("grunt:ws:*")
                async for msg in pubsub.listen():
                    if msg["type"] != "pmessage":
                        continue
                    full_key: str = (
                        msg["channel"].decode()
                        if isinstance(msg["channel"], bytes)
                        else msg["channel"]
                    )
                    channel = full_key.removeprefix("grunt:ws:")
                    data: str = (
                        msg["data"].decode() if isinstance(msg["data"], bytes) else msg["data"]
                    )
                    if channel == "__broadcast_users__":
                        await self._handle_broadcast_users(data)
                    else:
                        await self._send(channel, data)
            except Exception as e:
                log.warning("ws.redis_listener_error", error=str(e))
                await asyncio.sleep(2)  # retry after brief pause

    # Public broadcast API

    async def broadcast(self, channel: str, event: str, data: dict[str, Any]) -> None:
        message = json.dumps({"event": event, "data": data})
        await self._deliver(channel, message)

    async def broadcast_doc(
        self, doctype: str, doc_id: str, event: str, data: dict[str, Any]
    ) -> None:
        await self.broadcast(f"doc:{doctype}:{doc_id}", event, data)

    async def broadcast_list(self, doctype: str, event: str, data: dict[str, Any]) -> None:
        await self.broadcast(f"list:{doctype}", event, data)

    async def send_to_user(self, user: str, payload: dict[str, Any]) -> None:
        """Send a message to all WebSocket connections of user *user* (``User.name``)."""
        channel = f"user:{user}"
        message = json.dumps(payload)
        await self._deliver(channel, message)

    async def broadcast_all_users(self, payload: dict[str, Any]) -> None:
        """Broadcast a message to all connected user channels."""
        message = json.dumps(payload)
        if not await self._redis_publish("__broadcast_users__", message):
            await self._handle_broadcast_users(message)

    async def _handle_broadcast_users(self, message: str) -> None:
        """Called by the Redis listener for __broadcast_users__ channel."""
        for channel in list(self._connections):
            if channel.startswith("user:"):
                await self._send(channel, message)

    # Presence API

    def _presence_list(self, channel: str) -> list[dict[str, str]]:
        return list(self._presence.get(channel, {}).values())

    async def _presence_all(self, channel: str) -> list[dict[str, str]]:
        """Viewers of *channel* across every web process (this one's without Redis)."""
        r = shared.get()
        if r is None:
            return self._presence_list(channel)
        key = _PRESENCE_KEY + channel
        try:
            entries = {_text(f): v for f, v in (await r.hgetall(key)).items()}
            processes = sorted({f.split(":", 1)[0] for f in entries})
            alive = await r.mget([_ALIVE_KEY + p for p in processes]) if processes else []
            dead = {p for p, flag in zip(processes, alive, strict=True) if not flag}
            if stale := [f for f in entries if f.split(":", 1)[0] in dead]:
                await r.hdel(key, *stale)
            return [json.loads(v) for f, v in entries.items() if f not in stale]
        except Exception as exc:
            shared.failed("ws.presence_read_failed", exc)
            return self._presence_list(channel)

    async def _presence_store(
        self, channel: str, ws: WebSocket, user_info: dict[str, str] | None
    ) -> None:
        """Add (or with ``None`` remove) this connection's entry in Redis."""
        r = shared.get()
        if r is None:
            return
        key, field = _PRESENCE_KEY + channel, f"{SENDER}:{id(ws)}"
        try:
            if user_info is None:
                await r.hdel(key, field)
                return
            await r.set(_ALIVE_KEY + SENDER, 1, ex=_ALIVE_TTL)
            await r.hset(key, field, json.dumps(user_info))
            # Bounds a forgotten channel; the heartbeat filter handles a crash.
            await r.expire(key, 24 * 3600)
        except Exception as exc:
            shared.failed("ws.presence_write_failed", exc)
        self._ensure_heartbeat()

    def _ensure_heartbeat(self) -> None:
        task = self._heartbeat_task
        if task is None or task.done():
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    async def _heartbeat_loop(self) -> None:
        while any(self._presence.values()):
            r = shared.get()
            if r is not None:
                try:
                    await r.set(_ALIVE_KEY + SENDER, 1, ex=_ALIVE_TTL)
                except Exception as exc:
                    shared.failed("ws.heartbeat_failed", exc)
            await asyncio.sleep(_ALIVE_TTL / 3)

    async def _presence_broadcast(self, channel: str) -> None:
        users = await self._presence_all(channel)
        await self._deliver(
            channel, json.dumps({"event": "presence_update", "data": {"users": users}})
        )

    async def presence_join(self, channel: str, ws: WebSocket, user_info: dict[str, str]) -> None:
        self._presence.setdefault(channel, {})[id(ws)] = user_info
        await self._presence_store(channel, ws, user_info)
        await self._presence_broadcast(channel)

    async def presence_leave(self, channel: str, ws: WebSocket) -> None:
        presence = self._presence.get(channel, {})
        ws_id = id(ws)
        user_info = presence.pop(ws_id, None)
        if user_info is None:
            return
        await self._presence_store(channel, ws, None)

        # Release all field locks held by this connection
        locks = self._field_locks.get(channel, {})
        released = [f for f, u in list(locks.items()) if u.get("id") == user_info.get("id")]
        for field in released:
            locks.pop(field, None)
            await self._deliver(
                channel,
                json.dumps({"event": "field_unlocked", "data": {"field": field}}),
            )

        await self._presence_broadcast(channel)

    async def field_focus(self, channel: str, ws: WebSocket, fieldname: str) -> None:
        presence = self._presence.get(channel, {})
        user_info = presence.get(id(ws))
        if user_info is None:
            return
        self._field_locks.setdefault(channel, {})[fieldname] = user_info
        await self._deliver(
            channel,
            json.dumps({"event": "field_locked", "data": {"field": fieldname, "user": user_info}}),
        )

    async def field_blur(self, channel: str, fieldname: str) -> None:
        locks = self._field_locks.get(channel, {})
        if fieldname in locks:
            locks.pop(fieldname)
            await self._deliver(
                channel,
                json.dumps({"event": "field_unlocked", "data": {"field": fieldname}}),
            )


manager = ConnectionManager()


def _subprotocol_token(websocket: WebSocket) -> str | None:
    protocols = websocket.scope.get("subprotocols") or []
    if len(protocols) == 2 and protocols[0] == AUTH_SUBPROTOCOL:
        return protocols[1]
    return None


async def authenticate_ws(websocket: WebSocket) -> str | None:
    """Validate the JWT offered via ``Sec-WebSocket-Protocol``.

    Returns the user's id (``uid``) on success, or None on failure.
    """
    token = _subprotocol_token(websocket)
    if not token:
        log.info("ws.rejected", path=websocket.url.path, ip=client_ip(websocket), reason="no token")
        await websocket.close(code=4001)
        return None
    try:
        from grunt.auth.service import decode_access_token

        # Access tokens only - an MFA/enrollment challenge token carries a
        # ``sub`` too and must not open the user's realtime channel.
        payload = decode_access_token(token)
        if payload is None:
            raise ValueError("Invalid or non-access token")
        uid = payload.get("uid")
        if not uid:
            raise ValueError("No user in token")
        return uid
    except Exception as e:
        log.info("ws.rejected", path=websocket.url.path, ip=client_ip(websocket), reason=str(e))
        await websocket.close(code=4001)
        return None


def resolve_ws_site(websocket: WebSocket) -> str:
    """Resolve the site for a WebSocket (no SiteContextMiddleware on WS scope).

    Mirrors ``SiteContextMiddleware``: the Host header if it names a known site,
    otherwise the active-site fallback.
    """

    host = (websocket.headers.get("host") or "").split(":")[0]
    if host and host in site_manager.get_sites():
        return host
    return site_manager.get_active_site()


async def _ws_user_active(websocket: WebSocket, user_id: str) -> bool:
    """Whether *user_id* still exists and is active - a token outlives a
    deactivation by up to its lifetime, the realtime channels must not."""
    site = resolve_ws_site(websocket)
    site_token = _site_ctx.set(site)
    try:
        maker = site_manager.get_session_maker(site)
        async with maker() as session, user_context(session, site_manager.get_engine(site)):
            user = await get_user_by_id(user_id)
            return bool(user is not None and user.is_active)
    except Exception:
        log.warning("ws.user_check_failed", user=user_id)
        return False
    finally:
        _site_ctx.reset(site_token)


async def _authenticated_active(websocket: WebSocket) -> str | None:
    """:func:`authenticate_ws` for a channel of the user's own: also refused
    (4001) to a user deactivated since the token was issued."""
    user_id = await authenticate_ws(websocket)
    if user_id and not await _ws_user_active(websocket, user_id):
        log.info("ws.rejected", path=websocket.url.path, reason="inactive user")
        await websocket.close(code=4001)
        return None
    return user_id


async def _ws_user_can_read(
    websocket: WebSocket, user_id: str, doctype: str, doc_id: str | None
) -> bool:
    """Whether user *user_id* may read this DocType (``doc_id`` None = list room)
    or this specific document - the same gate the REST read paths apply.

    A realtime room carries document data (``doc_change``) and other users'
    presence, so joining it must require read access, not just a valid login.
    """

    site = resolve_ws_site(websocket)
    site_token = _site_ctx.set(site)
    try:
        maker = site_manager.get_session_maker(site)
        engine = site_manager.get_engine(site)
        async with maker() as session, user_context(session, engine):
            user = await get_user_by_id(user_id)
            if user is None or not user.is_active:
                return False
            dt = await doctype_registry.get_meta(doctype)
            if dt is None:
                return False
            from grunt.store.lookup import store_for

            if doc_id is None:
                # List room: the DocType-level read grant is all there is to check.
                return await permission_checker.check(dt, "read", user=user.name)
            # Document room: the row-level check, against the stored document -
            # the user is passed explicitly, so no user needs to be bound to the
            # context (this helper loads it, it does not run as it).
            row = await store_for(dt).get(doc_id, expand=[])
            if row is None:
                return False
            return await permission_checker.check(dt, "read", row, user=user.name)
    except Exception:
        log.warning("ws.authz_failed", doctype=doctype, doc_id=doc_id)
        return False
    finally:
        _site_ctx.reset(site_token)


async def _run_simple_channel(
    websocket: WebSocket, channel: str, subprotocol: str | None = None
) -> None:
    """Connect, relay ping/pong until disconnect - shared by ws_user/ws_site/ws_public.

    All three are the same channel lifecycle; they differ only in how
    *channel* is computed (and whether that requires authenticating first).
    """
    await manager.connect(websocket, channel, subprotocol)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
                if msg.get("action") == "ping":
                    await websocket.send_text('{"event":"pong"}')
            except json.JSONDecodeError:
                log.debug("ws.invalid_json", raw=raw)
    except WebSocketDisconnect:
        manager.disconnect(websocket, channel)


@router.websocket("/ws/user")
async def ws_user(
    websocket: WebSocket,
) -> None:
    """Per-user channel for notifications and realtime messages."""
    user_id = await _authenticated_active(websocket)
    if not user_id:
        return
    await _run_simple_channel(websocket, f"user:{user_id}", AUTH_SUBPROTOCOL)


@router.websocket("/ws/site")
async def ws_site(
    websocket: WebSocket,
) -> None:
    """Site-wide channel for authenticated users (activity feed, etc.).

    Declared before ``/ws/{doctype}`` so the literal path wins the match.
    """
    user_id = await _authenticated_active(websocket)
    if not user_id:
        return
    await _run_simple_channel(websocket, "site", AUTH_SUBPROTOCOL)


@router.websocket("/ws/public/{channel:path}")
async def ws_public(
    websocket: WebSocket,
    channel: str,
) -> None:
    """Public (unauthenticated) channel for displays and kiosks."""
    await _run_simple_channel(websocket, f"public:{channel}")


@router.websocket("/ws/{doctype}/{doc_id:path}")
async def ws_document(
    websocket: WebSocket,
    doctype: str,
    doc_id: str,
) -> None:
    """Subscribe to changes on a specific document.

    Supports presence tracking and field-level locking.

    Client -> Server actions:
      { "action": "ping" }
      { "action": "presence_join", "user": { "full_name": "...", "color": "#..." } }
        (the server adds ``id`` - the connection's ``User`` id)
      { "action": "presence_leave" }
      { "action": "field_focus", "field": "fieldname" }
      { "action": "field_blur",  "field": "fieldname" }

    Server -> Client events:
      { "event": "pong" }
      { "event": "doc_change",       "data": { ... } }
      { "event": "presence_update",  "data": { "users": [...] } }
      { "event": "field_locked",     "data": { "field": "...", "user": { ... } } }
      { "event": "field_unlocked",   "data": { "field": "..." } }
    """
    user_id = await authenticate_ws(websocket)
    if not user_id:
        return

    dt = await doctype_registry.get_meta(doctype)
    normalized_doctype = dt.name if dt is not None else doctype

    if not await _ws_user_can_read(websocket, user_id, normalized_doctype, doc_id):
        await websocket.close(code=4403)
        return

    channel = f"doc:{normalized_doctype}:{doc_id}"
    await manager.connect(websocket, channel, AUTH_SUBPROTOCOL)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                log.debug("ws.invalid_json", raw=raw)
                continue

            action = msg.get("action")
            if action == "ping":
                await websocket.send_text('{"event":"pong"}')
            elif action == "presence_join":
                # Who it is - the connection's account, not what the client says.
                user_info = {**(msg.get("user") or {}), "id": user_id}
                await manager.presence_join(channel, websocket, user_info)
            elif action == "presence_leave":
                await manager.presence_leave(channel, websocket)
            elif action == "field_focus":
                fieldname = msg.get("field", "")
                if fieldname:
                    await manager.field_focus(channel, websocket, fieldname)
            elif action == "field_blur":
                fieldname = msg.get("field", "")
                if fieldname:
                    await manager.field_blur(channel, fieldname)

    except WebSocketDisconnect:
        await manager.presence_leave(channel, websocket)
        manager.disconnect(websocket, channel)


@router.websocket("/ws/{doctype}")
async def ws_list(
    websocket: WebSocket,
    doctype: str,
) -> None:
    """Subscribe to list-level changes for a DocType."""
    user_id = await authenticate_ws(websocket)
    if not user_id:
        return

    dt = await doctype_registry.get_meta(doctype)
    normalized_doctype = dt.name if dt is not None else doctype

    if not await _ws_user_can_read(websocket, user_id, normalized_doctype, None):
        await websocket.close(code=4403)
        return

    channel = f"list:{normalized_doctype}"
    await manager.connect(websocket, channel, AUTH_SUBPROTOCOL)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
                if msg.get("action") == "ping":
                    await websocket.send_text('{"event":"pong"}')
            except json.JSONDecodeError:
                log.warning("json_decode_error_suppressed", exc_info=True)
    except WebSocketDisconnect:
        manager.disconnect(websocket, channel)
