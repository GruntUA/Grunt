"""An argument of the wrong type is the caller's mistake (422), not a 500."""

import pytest

from grunt.api.context import whitelist

LOGIN = "/api/v1/method/grunt.auth.user_api.login_api"
HERE = "/api/v1/method/tests.security.test_argument_types"


@whitelist(method="POST", allow_guest=True)
async def echo(
    text: str = "", number: int = 0, maybe: int | None = None, flag: bool = False, free=None
) -> list:
    return [text, number, maybe, flag, free]


@pytest.mark.parametrize("email", [{"$where": "1"}, ["a"], True])
async def test_sign_in_refuses_a_non_string_email(client, email):
    r = await client.post(LOGIN, json={"email": email, "password": "x"})
    assert r.status_code == 422
    assert "email" in r.json()["error"]["message"]


async def test_sign_in_refuses_a_non_string_password(client):
    r = await client.post(LOGIN, json={"email": "a@grunt.example.com", "password": {"a": 1}})
    assert r.status_code == 422


@pytest.mark.parametrize(
    "body",
    [{"number": "abc"}, {"number": {"a": 1}}, {"flag": [1]}, {"text": {"a": 1}}, {"maybe": "x"}],
)
async def test_wrong_scalars_are_refused(client, body):
    assert (await client.post(f"{HERE}.echo", json=body)).status_code == 422


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"text": 5}, ["5", 0, None, False, None]),
        ({"number": "7"}, ["", 7, None, False, None]),
        ({"flag": 1}, ["", 0, None, True, None]),
        # What clients send for "nothing" keeps passing.
        ({"maybe": ""}, ["", 0, "", False, None]),
        ({"text": None}, [None, 0, None, False, None]),
        ({"free": {"a": [1]}}, ["", 0, None, False, {"a": [1]}]),
    ],
)
async def test_what_can_be_read_as_the_type_passes(client, body, expected):
    r = await client.post(f"{HERE}.echo", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["data"] == expected


@pytest.mark.parametrize("value", [{"a": 1}, ["x"], 7, True])
async def test_providers_refuse_non_string_fields(client, value):
    auth = "/api/v1/auth"
    r = await client.post(f"{auth}/email/begin", json={"email": value})
    assert r.status_code == 422
    r = await client.post(f"{auth}/email/complete", json={"challenge_token": "x", "code": value})
    assert r.status_code == 422
    r = await client.post(f"{auth}/webauthn/begin", json={"email": value})
    assert r.status_code == 422
