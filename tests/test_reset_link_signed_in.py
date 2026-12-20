"""A password reset link of another account is refused while someone is
signed in (#472) - and kept, so it works after signing out."""

import pytest

_RESET = "/api/v1/method/grunt.auth.user_api.reset_password_api"
OWNER = "reset.owner@grunt.example.com"
OTHER = "reset.other@grunt.example.com"


@pytest.fixture
async def accounts(ctx):
    from grunt.auth.service import create_access_token, create_password_reset_token
    from grunt.auth.users import create_user

    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        owner = await create_user(OWNER, "Str0ngPass", "R", "Owner", None)
        other = await create_user(OTHER, "Str0ngPass", "R", "Other", None)
        token = await create_password_reset_token(owner.id)
        await ctx.db._session().commit()
        return {
            "token": token,
            OWNER: {"Authorization": f"Bearer {create_access_token(owner)}"},
            OTHER: {"Authorization": f"Bearer {create_access_token(other)}"},
        }


async def _reset(client, token, headers=None):
    body = {"token": token, "new_password": "N3wPassword!"}
    return await client.post(_RESET, json=body, headers=headers or {})


async def test_another_signed_in_user_is_refused_and_the_link_kept(client, accounts):
    r = await _reset(client, accounts["token"], accounts[OTHER])
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "PERMISSION_DENIED"

    r = await _reset(client, accounts["token"])  # signed out: the link still works
    assert r.status_code == 200, r.text


async def test_the_owner_signed_in_may_reset(client, accounts):
    r = await _reset(client, accounts["token"], accounts[OWNER])
    assert r.status_code == 200, r.text
