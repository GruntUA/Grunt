"""``/api/v1/method/{path}`` answers only the HTTP method a whitelisted method declares."""

from typing import Any

from fastapi import Request
from fastapi.responses import PlainTextResponse

import grunt
from grunt.api.context import whitelist

_BASE = "/api/v1/method/tests.test_method_dispatch_verbs"


@whitelist(method="GET", allow_guest=True)
async def echo_get(names: list[str], limit: int = 0, label: str = "") -> dict[str, Any]:
    return {"names": names, "limit": limit, "label": label}


@whitelist(method="POST", allow_guest=True)
async def echo_post(names: list[str]) -> dict[str, Any]:
    return {"names": names}


@whitelist(method="PUT", allow_guest=True)
async def echo_put(name: str, value: dict) -> dict[str, Any]:
    return {"name": name, "value": value}


@whitelist(method="DELETE", allow_guest=True)
async def echo_delete(name: str) -> dict[str, Any]:
    return {"deleted": name}


@whitelist(method="POST", perm="grunt.manage_users")
async def guarded_post() -> bool:
    return True


@whitelist(method="GET", allow_guest=True)
async def raw_filters(filters: str | None = None) -> dict[str, Any]:
    return {"type": type(filters).__name__, "filters": filters}


@whitelist(method="GET", allow_guest=True)
async def request_path(request: Request) -> str:
    return request.url.path


@whitelist(method="GET", allow_guest=True)
async def text_get() -> PlainTextResponse:
    return PlainTextResponse("hello")


async def test_get_method_rejects_post_405_with_allow(client):
    r = await client.post(f"{_BASE}.echo_get", json={"names": ["a"]})
    assert r.status_code == 405
    assert r.headers["allow"] == "GET"
    assert r.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


async def test_post_method_rejects_get_405(client):
    r = await client.get(f"{_BASE}.echo_post", params={"names": '["a"]'})
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"


async def test_405_before_permission_check(client):
    r = await client.get(f"{_BASE}.guarded_post")
    assert r.status_code == 405  # not 401/403: the verb is checked first


async def test_get_list_arg_from_query_json(client):
    r = await client.get(
        f"{_BASE}.echo_get", params={"names": '["a","b"]', "limit": "5", "label": "12"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"names": ["a", "b"], "limit": 5, "label": "12"}


async def test_head_counts_as_get(client):
    r = await client.head(f"{_BASE}.text_get")
    assert r.status_code == 200


async def test_post_body_args(client):
    r = await client.post(f"{_BASE}.echo_post", json={"names": ["x"]})
    assert r.status_code == 200
    assert r.json()["data"] == {"names": ["x"]}


async def test_delete_args_from_query(client):
    r = await client.delete(f"{_BASE}.echo_delete", params={"name": "N-1"})
    assert r.status_code == 200
    assert r.json()["data"] == {"deleted": "N-1"}


async def test_put_body_args(client):
    r = await client.put(f"{_BASE}.echo_put", json={"name": "N-1", "value": {"a": 1}})
    assert r.status_code == 200
    assert r.json()["data"] == {"name": "N-1", "value": {"a": 1}}


async def test_response_object_via_get(client):
    r = await client.get(f"{_BASE}.text_get")
    assert r.status_code == 200
    assert r.text == "hello"


async def _script(ctx, method: str, verb: str | None) -> None:
    values = {"script_type": "API", "api_method": method, "script": "grunt.response = params"}
    if verb:
        values["http_method"] = verb
    await ctx.new_doc("ServerScript", values)
    await ctx.get_session().commit()


async def test_server_script_routed_by_api_method_and_verb(ctx, client, auth_headers):
    await _script(ctx, "verb_probe", "GET")
    r = await client.get("/api/v1/method/verb_probe", params={"x": "1"}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["response"] == {"x": 1}
    r = await client.post("/api/v1/method/verb_probe", json={}, headers=auth_headers)
    assert r.status_code == 405
    assert r.headers["allow"] == "GET"


async def test_server_script_without_verb_is_post(ctx, client, auth_headers):
    await _script(ctx, "verb_default", None)
    r = await client.post("/api/v1/method/verb_default", json={"y": 2}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["response"] == {"y": 2}


async def test_unknown_path_is_404(client):
    r = await client.get("/api/v1/method/no_such_method_anywhere")
    assert r.status_code == 404


def test_grunt_exports_whitelist():
    assert grunt.whitelist is whitelist


def test_file_script_header_declares_http_method():
    from grunt.scripting.file_scripts import _parse_script_meta

    meta = _parse_script_meta("# Script Type: API\n# HTTP Method: GET\n")
    assert meta["http_method"] == "GET"


@whitelist(method=("GET", "POST"), allow_guest=True)
async def both(x: str = "") -> str:
    return x


async def test_method_with_two_verbs_answers_both(client):
    assert (await client.get(f"{_BASE}.both", params={"x": "a"})).json()["data"] == "a"
    assert (await client.post(f"{_BASE}.both", json={"x": "b"})).json()["data"] == "b"
    r = await client.delete(f"{_BASE}.both")
    assert r.status_code == 405
    assert r.headers["allow"] == "GET, POST"


async def test_optional_str_param_keeps_raw_json_text(client):
    # A method that decodes its own JSON (filters: str | None) gets the text, not a dict.
    r = await client.get(f"{_BASE}.raw_filters", params={"filters": '{"status": "Open"}'})
    assert r.status_code == 200
    assert r.json()["data"] == {"type": "str", "filters": '{"status": "Open"}'}


async def test_unknown_query_params_are_dropped(client):
    """A link gains parameters the method never asked for (utm_source, a
    crawler's own): they used to end the call in a TypeError - 500."""
    r = await client.get(
        f"{_BASE}.echo_get", params={"names": '["a"]', "utm_source": "x", "label": "l"}
    )
    assert r.status_code == 200
    assert r.json()["data"] == {"names": ["a"], "limit": 0, "label": "l"}


async def test_twice_escaped_query_param_is_repaired(client):
    """``&amp;limit=2`` in a link HTML-escaped twice arrives as ``amp;limit``."""
    r = await client.get(f"{_BASE}.echo_get?names=%5B%22a%22%5D&amp;limit=2")
    assert r.status_code == 200
    assert r.json()["data"]["limit"] == 2


async def test_unknown_body_params_are_422(client):
    r = await client.post(f"{_BASE}.echo_post", json={"names": ["a"], "bogus": 1})
    assert r.status_code == 422
    assert "bogus" in r.text


async def test_twice_escaped_str_param_keeps_raw_text(client):
    """Repaired before the coercion: ``amp;filters=123`` reaches a ``str`` param as text."""
    r = await client.get(f"{_BASE}.raw_filters?x=1&amp;filters=123")
    assert r.status_code == 200
    assert r.json()["data"] == {"type": "str", "filters": "123"}


async def test_request_param_is_never_taken_from_the_query(client):
    r = await client.get(f"{_BASE}.request_path", params={"request": "x"})
    assert r.status_code == 200
    assert r.json()["data"].endswith(".request_path")
