"""Security PoC: subscribing to a document's realtime room (or a DocType's
list room) must require read access to it. A room carries doc_change payloads
and other users' presence, so a valid login alone must not be enough.

Exercises ``_ws_user_can_read`` directly (a full WebSocket handshake needs a
WS-capable client the suite doesn't have); the handlers call it and close with
code 4403 when it returns False.
"""

from typing import cast

import pytest
from starlette.websockets import WebSocket

SECRET = {
    "name": "WsSecret",
    "label": "Ws Secret",
    "module": "core",
    "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
    "permissions": [
        {"role": "Owner", "actions": ["read", "write", "create"], "match": "owner == user"},
    ],
}


class _StubWS:
    def __init__(self) -> None:
        self.headers = {"host": "__pytest__"}


def _ws() -> WebSocket:
    return cast("WebSocket", _StubWS())


@pytest.fixture
def _point_site_manager_at_test_db(monkeypatch, db_session, engine):
    """The WS helper opens its own session via site_manager; in tests that must
    resolve to the test engine, not a real site DB."""
    import contextlib

    from grunt.site.manager import site_manager

    @contextlib.asynccontextmanager
    async def _maker_cm():
        yield db_session

    def _get_session_maker(_site):
        return _maker_cm

    monkeypatch.setattr(site_manager, "get_session_maker", _get_session_maker)
    monkeypatch.setattr(site_manager, "get_engine", lambda _site=None: engine)
    monkeypatch.setattr(site_manager, "get_sites", lambda: ["__pytest__"])


@pytest.fixture
async def _secret(ctx):
    from grunt.api.v1.meta import save_doctype
    from grunt.auth.users import create_user

    await save_doctype(doctype_data={**SECRET, "__is_new": True})
    owner = await create_user("owner@grunt.example.com", "", "T", "U", None)
    await ctx.save_doc("User", owner.id, {"roles": [{"role_name": "Owner"}]})
    # stranger holds the Owner role too -> may open the list room, but the
    # row-level match keeps them out of someone else's document room.
    stranger = await create_user("stranger@grunt.example.com", "", "T", "U", None)
    await ctx.save_doc("User", stranger.id, {"roles": [{"role_name": "Owner"}]})
    # outsider has no grant at all -> denied even the list room.
    outsider = await create_user("outsider@grunt.example.com", "", "T", "U", None)
    await ctx.save_doc("User", outsider.id, {"roles": []})
    doc = await ctx.new_doc("WsSecret", {"title": "classified"})
    await ctx.set_value("WsSecret", doc["name"], "owner", owner.id)
    await ctx.db._session().commit()
    # The room is joined by the token's User id.
    return {"doc": doc["name"], "owner": owner.id, "stranger": stranger.id, "outsider": outsider.id}


@pytest.mark.asyncio
async def test_non_reader_cannot_join_document_room(ctx, _secret, _point_site_manager_at_test_db):
    from grunt.api.v1.ws import _ws_user_can_read

    # Owner may read it; a stranger may not.
    doc = _secret["doc"]
    assert await _ws_user_can_read(_ws(), _secret["owner"], "WsSecret", doc)
    assert not await _ws_user_can_read(_ws(), _secret["stranger"], "WsSecret", doc)


@pytest.mark.asyncio
async def test_non_reader_cannot_join_list_room(ctx, _secret, _point_site_manager_at_test_db):
    from grunt.api.v1.ws import _ws_user_can_read

    # doc_id=None -> DocType-level read gate for the list room.
    assert await _ws_user_can_read(_ws(), _secret["owner"], "WsSecret", None)
    assert not await _ws_user_can_read(_ws(), _secret["outsider"], "WsSecret", None)


@pytest.mark.asyncio
async def test_virtual_doctype_room_checks_the_stored_document(ctx, _point_site_manager_at_test_db):
    """A virtual DocType has no table; the document-room check reads the
    document from its store (no missing-table crash that fails closed for
    everyone) - and a document the store doesn't have is not readable."""
    from grunt.api.v1.meta import save_doctype
    from grunt.api.v1.ws import _ws_user_can_read
    from grunt.auth.users import create_user
    from grunt.document.base import Document
    from grunt.document.registry import document_registry
    from grunt.store.virtual import VirtualStore

    class _Store(VirtualStore):
        async def rows(self, query):
            return [{"name": "anything", "title": "A"}]

    class _WsVirtual(Document):
        store_class = _Store

    document_registry.register("WsVirtual", _WsVirtual)

    await save_doctype(
        doctype_data={
            "name": "WsVirtual",
            "label": "Ws Virtual",
            "module": "core",
            "storage": "virtual",
            "fields": [{"fieldname": "title", "label": "T", "fieldtype": "Data"}],
            "permissions": [{"role": "All", "actions": ["read"]}],
            "__is_new": True,
        }
    )
    user = await create_user("wsv@grunt.example.com", "", "A", "D", None)
    await ctx.save_doc("User", user.id, {"roles": []})
    await ctx.db._session().commit()

    try:
        # A read grant exists for "All" -> allowed, without ever touching a table.
        assert await _ws_user_can_read(_ws(), str(user.id), "WsVirtual", "anything")
        assert not await _ws_user_can_read(_ws(), str(user.id), "WsVirtual", "missing")
    finally:
        document_registry._controllers.pop("WsVirtual", None)


@pytest.mark.asyncio
async def test_deactivated_user_loses_own_channels(ctx, _secret, _point_site_manager_at_test_db):
    """``/ws/user`` and ``/ws/site`` take the user from a token that outlives a
    deactivation - the channel must check the account is still active."""
    from grunt.api.v1.ws import _ws_user_active

    owner = _secret["owner"]
    assert await _ws_user_active(_ws(), owner)
    await ctx.set_value("User", owner, "is_active", False)
    await ctx.db._session().commit()
    assert not await _ws_user_active(_ws(), owner)
    assert not await _ws_user_active(_ws(), "no-such-user")
