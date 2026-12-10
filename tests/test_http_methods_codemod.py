"""``grunt codemod http-methods`` - declare ``method=`` on every whitelisted method."""

import ast
from pathlib import Path

from grunt.utils.http_methods_codemod import candidates, rewrite_js, rewrite_python


def test_adds_post_to_bare_decorator():
    src = "@whitelist()\nasync def f():\n    pass\n"
    assert rewrite_python(src) == '@whitelist(method="POST")\nasync def f():\n    pass\n'


def test_adds_post_to_decorator_without_call():
    src = "@grunt.whitelist\nasync def f():\n    pass\n"
    assert rewrite_python(src) == '@grunt.whitelist(method="POST")\nasync def f():\n    pass\n'


def test_adds_post_keeps_perm():
    src = '@whitelist(perm="grunt.manage_email")\nasync def f():\n    pass\n'
    out = rewrite_python(src)
    assert out == '@whitelist(method="POST", perm="grunt.manage_email")\nasync def f():\n    pass\n'


def test_positional_allow_guest_becomes_keyword():
    src = "@whitelist(True)\nasync def f():\n    pass\n"
    out = rewrite_python(src)
    assert out == '@whitelist(method="POST", allow_guest=True)\nasync def f():\n    pass\n'


def test_session_cookie_gets_get():
    src = "@whitelist(session_cookie=True)\nasync def f():\n    pass\n"
    out = rewrite_python(src)
    assert out == '@whitelist(method="GET", session_cookie=True)\nasync def f():\n    pass\n'


def test_existing_method_untouched():
    src = '@whitelist(method="GET")\nasync def f():\n    pass\n'
    assert rewrite_python(src) == src


def test_multiline_and_non_ascii_before_decorator():
    src = (
        "# Ґрунт: коментар\n"
        "class A:\n"
        "    @staticmethod\n"
        "    @whitelist(\n"
        '        roles=["System Manager"],\n'
        "    )\n"
        "    async def f():  # ї\n"
        "        pass\n"
    )
    out = rewrite_python(src)
    assert '    @whitelist(method="POST", \n        roles=["System Manager"],\n    )' in out
    compile(out, "x.py", "exec")


def test_other_decorators_untouched():
    src = "@router.get('/x')\nasync def f():\n    pass\n"
    assert rewrite_python(src) == src


def test_object_call_rewritten_to_positional():
    src = "const r = await grunt.call({ method: 'a.b.c', args: { x: { y: 1 } } })\n"
    assert rewrite_js(src) == "const r = await grunt.call('a.b.c', { x: { y: 1 } })\n"


def test_object_call_without_args():
    src = 'await grunt.call({\n  method: "a.b.c",\n})\n'
    assert rewrite_js(src) == 'await grunt.call("a.b.c")\n'


def test_object_call_with_unknown_prop_left_alone():
    src = "grunt.call({ method: 'a', args: {}, freeze: true })"
    assert rewrite_js(src) == src


def test_object_call_shorthand_props():
    src = "return grunt.call({ method: `${API}.${m}`, args })"
    assert rewrite_js(src) == "return grunt.call(`${API}.${m}`, args)"


def test_positional_call_untouched():
    src = "grunt.call('a.b', { x: 1 })"
    assert rewrite_js(src) == src


def test_candidates_skip_methods_that_save(tmp_path: Path):
    pkg = tmp_path / "app" / "app"
    pkg.mkdir(parents=True)
    (pkg / "api.py").write_text(
        "@whitelist()\n"
        "async def get_items():\n"
        "    return []\n\n"
        "@whitelist()\n"
        "async def get_and_touch(name):\n"
        "    doc = await X.get_doc(name)\n"
        "    await doc.save()\n\n"
        "@whitelist()\n"
        "async def send_mail():\n"
        "    return 1\n\n"
        '@whitelist(method="GET")\n'
        "async def list_done():\n"
        "    return []\n"
    )
    assert candidates(tmp_path / "app") == ["app.api.get_items"]


def test_parenthesized_positional_stays_valid_python():
    out = rewrite_python("@whitelist((True))\nasync def f(): ...\n")
    ast.parse(out)
    assert 'method="POST", allow_guest=(True)' in out


def test_js_call_with_a_comment_is_left_alone():
    src = "grunt.call({ method: 'a', args: {} // note\n})"
    assert rewrite_js(src) == src
