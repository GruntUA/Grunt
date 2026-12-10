"""Read hooks fail closed (#437).

An ``after_read`` hook that masks data, or a ``before_read`` hook that refuses
a read, must not be skipped by an error: a failing read hook fails the read.
Hooks of the other events stay best-effort.
"""

from collections.abc import Callable

import pytest

import grunt
import grunt.hooks as hooks
from grunt.errors import APIError
from tests.support import make_user

pytestmark = pytest.mark.asyncio

ITEM_DT = {
    "name": "SrhItem",
    "label": "Srh Item",
    "module": "core",
    "title_field": "title",
    "track_views": True,
    "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
    ],
}


@pytest.fixture
async def item(ctx) -> str:
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**ITEM_DT, "__is_new": True})
    doc = await ctx.new_doc("SrhItem", {"title": "One"})
    await ctx.db._session().commit()
    return doc["name"]


@pytest.fixture
def hook():
    """Register ``fn`` on an event of ``SrhItem``; unregistered afterwards."""
    added: list[tuple[str, Callable]] = []

    def register(event: str, fn: Callable) -> None:
        hooks.on_doc("SrhItem", event)(fn)
        added.append((event, fn))

    yield register
    for event, fn in added:
        hooks.DOC_EVENT_REGISTRY["SrhItem"][event] = [
            h for h in hooks.DOC_EVENT_REGISTRY["SrhItem"][event] if h["handler"] is not fn
        ]


async def _broken(**kwargs) -> None:
    raise RuntimeError("masking failed")


async def test_failing_after_read_fails_get_doc(item, hook):
    hook("after_read", _broken)
    with pytest.raises(RuntimeError):
        await grunt.get_doc("SrhItem", item)


async def test_failing_after_read_fails_get_list(item, hook):
    hook("after_read", _broken)
    with pytest.raises(RuntimeError):
        await grunt.get_list("SrhItem")


async def test_failing_after_read_fails_get_value(item, hook):
    hook("after_read", _broken)
    with pytest.raises(RuntimeError):
        await grunt.get_value("SrhItem", item, "title")


async def test_before_read_api_error_keeps_status(item, hook):
    async def refuse(**kwargs) -> None:
        raise APIError(403, "PERMISSION_DENIED", "No")

    hook("before_read", refuse)
    with pytest.raises(APIError) as err:
        await grunt.get_doc("SrhItem", item)
    assert err.value.status_code == 403


async def test_strict_stops_later_hooks(item, hook):
    ran: list[str] = []

    async def later(**kwargs) -> None:
        ran.append("later")

    hook("after_read", _broken)
    hook("after_read", later)
    with pytest.raises(RuntimeError):
        await grunt.get_doc("SrhItem", item)
    assert ran == []


async def test_failing_after_save_is_swallowed(ctx, item, hook):
    hook("after_save", _broken)
    doc = await ctx.new_doc("SrhItem", {"title": "Two"})
    assert doc["title"] == "Two"


async def test_record_view_failure_does_not_break_read(item, db_session, engine, monkeypatch):
    """``record_view`` is an observer: its failure never fails the read."""
    import grunt.activity as activity

    def broken():
        raise RuntimeError("view log down")

    monkeypatch.setattr(activity, "require_session", broken)
    reader = make_user("reader@example.com", roles=["System Manager"])
    async with grunt.context(db_session, engine, reader):
        doc = await grunt.get_doc("SrhItem", item)
    assert doc["title"] == "One"


# A secret masked by an ``after_read`` hook can't be probed by a query either:
# which rows match a filter, or ``max(secret)``, would tell it. Its fields are
# the DocType's ``masked_fields`` - System Manager's queries included.
SECRETS = [
    ("EmailAccount", "smtp_password"),
    ("StorageRemote", "client_secret"),
    ("StorageRemote", "oauth_token"),
    ("StorageRemote", "secret_access_key"),
    ("StorageRemote", "password"),
    ("ConnectedApp", "client_secret"),
    ("OAuthToken", "access_token"),
    ("OAuthToken", "refresh_token"),
]


@pytest.mark.parametrize(("doctype", "field"), SECRETS)
async def test_masked_secrets_cannot_be_queried(ctx, db_session, engine, doctype, field):
    from fastapi import HTTPException

    admin = make_user("admin@example.com", roles=["System Manager"])
    async with grunt.context(db_session, engine, admin):
        probes = [
            grunt.get_list(doctype, filters={f"{field}__like": "a%"}),
            grunt.aggregate(doctype, aggregations={"x": f"max({field})"}),
        ]
        for probe in probes:
            with pytest.raises(HTTPException) as exc:
                await probe
            assert exc.value.status_code == 403
