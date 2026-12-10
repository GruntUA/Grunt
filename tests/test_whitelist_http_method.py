"""``@whitelist(method=...)`` - every whitelisted method declares its HTTP method."""

import pytest

from grunt.api.context import whitelist


def test_missing_method_raises():
    with pytest.raises(TypeError, match="method="):

        @whitelist()
        async def f():
            pass


def test_bare_decorator_raises():
    with pytest.raises(TypeError, match="method="):

        @whitelist
        async def f():
            pass


def test_unknown_method_raises():
    with pytest.raises(TypeError, match="PATCH"):

        @whitelist(method="PATCH")  # type: ignore[arg-type]
        async def f():
            pass


def test_session_cookie_requires_get():
    with pytest.raises(TypeError, match="session_cookie"):

        @whitelist(method="POST", session_cookie=True)
        async def f():
            pass


def test_allow_guest_positional_rejected():
    with pytest.raises(TypeError):
        whitelist(True)  # type: ignore[misc]


@pytest.mark.parametrize("verb", ["GET", "POST", "PUT", "DELETE"])
def test_http_method_attribute_set(verb):
    @whitelist(method=verb)
    async def f():
        pass

    assert f.__dict__["_http_method"] == verb
    assert f.__dict__["_whitelisted"] is True


def test_http_method_on_permission_wrapper():
    @whitelist(method="DELETE", perm="grunt.manage_users")
    async def f():
        pass

    assert f.__dict__["_http_method"] == "DELETE"


def test_several_methods_for_one_fixed_url():
    # A URL others hold (a letter's unsubscribe link: GET shows, one-click POST acts).
    @whitelist(method=("GET", "POST"), allow_guest=True)
    async def f():
        pass

    assert f.__dict__["_http_methods"] == ("GET", "POST")
    assert f.__dict__["_http_method"] == "GET"


def test_several_methods_validated():
    with pytest.raises(TypeError):

        @whitelist(method=("GET", "PATCH"))  # type: ignore[arg-type]
        async def f():
            pass
