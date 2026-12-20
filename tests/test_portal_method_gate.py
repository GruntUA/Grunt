"""A website (site-only) user reaches over HTTP only the methods marked
``portal=True`` and those open to guests - not the workspace's API."""

import pytest

from grunt.api.context import whitelist

_BASE = "/api/v1/method/tests.test_portal_method_gate"
PORTAL = "portal.gate@grunt.example.com"
STAFF = "staff.gate@grunt.example.com"


@whitelist(method="GET")
async def workspace_only() -> str:
    return "workspace"


@whitelist(method="GET", portal=True)
async def for_portal() -> str:
    return await workspace_only()  # a Python call is not gated


@whitelist(method="GET", allow_guest=True)
async def for_guests() -> str:
    return "guests"


@pytest.fixture
async def tokens(ctx):
    from grunt.auth.service import create_access_token
    from grunt.auth.users import create_user, get_user_by_email

    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        await ctx.new_doc("Role", {"role_name": "Gate Citizen", "site_only": 1})
        await ctx.new_doc("Role", {"role_name": "Gate Clerk"})
        for email, role in ((PORTAL, "Gate Citizen"), (STAFF, "Gate Clerk")):
            user = await create_user(email, "Str0ngPass", "G", "U", None)
            await ctx.save_doc("User", user.id, {"roles": [{"role_name": role}]})
        await ctx.db._session().commit()
        out = {}
        for email in (PORTAL, STAFF):
            user = await get_user_by_email(email)
            assert user is not None
            out[email] = {"Authorization": f"Bearer {create_access_token(user)}"}
        return out


async def test_a_portal_user_gets_403_from_a_workspace_method(client, tokens):
    r = await client.get(f"{_BASE}.workspace_only", headers=tokens[PORTAL])
    assert r.status_code == 403


async def test_a_portal_user_reaches_marked_and_guest_methods(client, tokens):
    r = await client.get(f"{_BASE}.for_portal", headers=tokens[PORTAL])
    assert r.status_code == 200
    assert r.json()["data"] == "workspace"
    r = await client.get(f"{_BASE}.for_guests", headers=tokens[PORTAL])
    assert r.status_code == 200


async def test_a_portal_user_can_still_sign_in_and_see_who_they_are(client, tokens):
    r = await client.get("/api/v1/method/grunt.auth.user_api.whoami", headers=tokens[PORTAL])
    assert r.status_code == 200
    assert r.json()["data"]["site_only"] is True


async def test_a_workspace_user_is_not_gated(client, tokens):
    r = await client.get(f"{_BASE}.workspace_only", headers=tokens[STAFF])
    assert r.status_code == 200


async def test_a_server_script_opens_to_portal_users_with_its_box(ctx, client, tokens):
    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        for method, portal in (("gate_script_desk", 0), ("gate_script_portal", 1)):
            await ctx.new_doc(
                "ServerScript",
                {
                    "script_type": "API",
                    "api_method": method,
                    "http_method": "GET",
                    "portal": portal,
                    "script": "grunt.response = 'ok'",
                },
            )
        await ctx.db._session().commit()

    r = await client.get("/api/v1/method/gate_script_desk", headers=tokens[PORTAL])
    assert r.status_code == 403
    r = await client.get("/api/v1/method/gate_script_portal", headers=tokens[PORTAL])
    assert r.status_code == 200, r.text
    r = await client.get("/api/v1/method/gate_script_desk", headers=tokens[STAFF])
    assert r.status_code == 200, r.text


def test_a_script_file_opens_to_portal_users_with_a_header():
    from grunt.scripting.file_scripts import _flag, _parse_script_meta

    meta = _parse_script_meta("# Script Type: API\n# Portal: true\ngrunt.response = 1\n")
    assert _flag(meta.get("portal"))
    assert not _flag(_parse_script_meta("# Script Type: API\n").get("portal"))
