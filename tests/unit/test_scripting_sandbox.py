"""Regression test for the Server Script sandbox escape (2026-08-13).

The pre-fix implementation ran plain exec() with a restricted __builtins__
dict, "validated" only by a text-substring blocklist. That blocklist never
saw this payload — it builds the target class name at runtime instead of
typing it literally, and reaches it via attribute traversal, which the old
validator didn't restrict at all:

    target = chr(80)+chr(111)+chr(112)+chr(101)+chr(110)  # "Popen"
    for c in str.__mro__[-1].__subclasses__():
        if c.__name__ == target:
            c(['id'], stdout=-1)  # arbitrary shell command execution

This was verified as a *working* exploit against the old implementation —
`validate_script()` returned zero errors, and exec() ran the payload,
producing real shell command output. This test must always fail loudly
(assert the exploit is rejected) — if it ever starts passing (the exploit
succeeding), the sandbox has regressed.
"""

from types import ModuleType

import pytest

from grunt.scripting.safe_globals import build_safe_globals, compile_script, validate_script
from grunt.scripting.server_script import ServerScriptRunner

# The exact payload that achieved shell command execution against the old
# text-substring "validator" + plain exec() implementation.
_SUBCLASS_TRAVERSAL_EXPLOIT = """
target_name = chr(80) + chr(111) + chr(112) + chr(101) + chr(110)
found = None
for c in str.__mro__[-1].__subclasses__():
    if c.__name__ == target_name:
        found = c
proc = found(['id'], stdout=-1)
grunt.response = {"escaped": True, "output": proc.stdout.read()}
"""

# Bypasses that avoid dunder syntax entirely by going through the object's
# own regular (non-underscore) attributes rather than __class__ walking.
_OTHER_ESCAPE_ATTEMPTS = [
    # Direct dunder access, no obfuscation.
    "x = str.__mro__[-1].__subclasses__()",
    # Reaching __globals__ off a function object.
    "x = (lambda: None).__globals__",
    # __builtins__ off a module-like object.
    "x = ().__class__.__base__.__subclasses__",
]


class TestSandboxEscapeBlocked:
    def test_subclass_traversal_exploit_rejected_by_validate_script(self):
        errors = validate_script(_SUBCLASS_TRAVERSAL_EXPLOIT)
        assert errors, "the exploit must be rejected at validation time"

    def test_subclass_traversal_exploit_rejected_by_compile(self):
        result = compile_script(_SUBCLASS_TRAVERSAL_EXPLOIT)
        assert result.errors, "the exploit must fail to compile"
        assert result.code is None

    @pytest.mark.parametrize("payload", _OTHER_ESCAPE_ATTEMPTS)
    def test_other_dunder_escapes_rejected(self, payload):
        errors = validate_script(payload)
        assert errors, f"expected rejection for: {payload!r}"

    @pytest.mark.asyncio
    async def test_full_execute_pipeline_blocks_exploit(self):
        """End-to-end: ServerScriptRunner.execute() — the actual code path a
        real Server Script document runs through — must refuse to run this,
        not just the standalone validate_script()/compile_script() helpers.
        """
        runner = ServerScriptRunner()
        result = await runner.execute(_SUBCLASS_TRAVERSAL_EXPLOIT)
        assert result.success is False
        assert result.response == {}

    @pytest.mark.asyncio
    async def test_trusted_scripts_are_also_sandboxed(self):
        """`trusted=True` (file-based app scripts) skips the friendlier
        pre-check, but must still run under the same RestrictedPython
        compile — trusted only means "shipped with the app's own source",
        not "gets full unrestricted Python".
        """
        runner = ServerScriptRunner()
        result = await runner.execute(_SUBCLASS_TRAVERSAL_EXPLOIT, trusted=True)
        assert result.success is False


class TestSafeGlobalsNoDangerousNames:
    def test_no_import_builtin(self):
        g = build_safe_globals()
        assert "__import__" not in g["__builtins__"]

    def test_no_eval_or_exec_builtin(self):
        g = build_safe_globals()
        assert "eval" not in g["__builtins__"]
        assert "exec" not in g["__builtins__"]

    def test_no_open_builtin(self):
        g = build_safe_globals()
        assert "open" not in g["__builtins__"]

    def test_no_raw_getattr_or_hasattr(self):
        """Plain (unguarded) getattr/hasattr would let a script reconstruct
        dunder attribute access dynamically even with safer_getattr wired
        as `_getattr_` — they must not be exposed as callable names at all.
        """
        g = build_safe_globals()
        assert "getattr" not in g["__builtins__"]
        assert "hasattr" not in g["__builtins__"]


def _run(source: str) -> dict:
    result = compile_script(source)
    assert not result.errors, result.errors
    assert result.code is not None
    g = build_safe_globals()
    exec(result.code, g)  # noqa: S102 - restricted code under the sandbox globals
    return g


class TestEncodingAndHashingFacades:
    """``base64`` / ``hashlib`` / ``hmac`` for integrations (Basic auth,
    signatures, payload checksums) - narrow facades, never the live modules."""

    def test_base64_round_trip(self):
        g = _run(
            "token = base64.b64encode('user:pass'.encode()).decode()\n"
            "back = base64.b64decode(token).decode()\n"
            "url = base64.urlsafe_b64encode(bytes([251, 255])).decode()\n"
            "url_back = list(base64.urlsafe_b64decode(url))\n"
        )
        assert g["token"] == "dXNlcjpwYXNz"
        assert g["back"] == "user:pass"
        assert g["url"] == "-_8="
        assert g["url_back"] == [251, 255]

    def test_hash_digests(self):
        g = _run(
            "a = hashlib.sha256(b'abc').hexdigest()\n"
            "h = hashlib.sha1()\n"
            "h.update(b'abc')\n"
            "b = h.hexdigest()\n"
            "c = hashlib.md5(b'abc').hexdigest()\n"
            "d = len(hashlib.sha512(b'abc').digest())\n"
        )
        assert g["a"] == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        assert g["b"] == "a9993e364706816aba3e25717850c26c9cd0d89d"
        assert g["c"] == "900150983cd24fb0d6963f7d28e17f72"
        assert g["d"] == 64

    def test_hmac_signature(self):
        g = _run(
            "sig = hmac.new(b'key', b'msg', hashlib.sha256).hexdigest()\n"
            "by_name = hmac.new(b'key', b'msg', 'sha256').hexdigest()\n"
            "same = hmac.compare_digest(sig, by_name)\n"
            "raw = hmac.digest(b'key', b'msg', 'sha256').hex()\n"
        )
        expected = "2d93cbc1be167bcb1637a4a23cbff01a7878f0c50ee833954ea5221bb1b8c628"
        assert g["sig"] == g["by_name"] == g["raw"] == expected
        assert g["same"] is True

    @pytest.mark.parametrize("name", ["base64", "hashlib", "hmac"])
    def test_facade_is_not_the_module(self, name):
        """A live module's public attributes reach other modules
        (``hmac._hashlib`` is blocked, but ``base64.binascii`` / ``hmac.warnings``
        are public) - only plain callables may be exposed."""
        facade = build_safe_globals()["__builtins__"][name]
        for attr, value in vars(facade).items():
            assert not isinstance(value, ModuleType), f"{name}.{attr} is a module"
        for module_attr in ("binascii", "struct", "warnings", "_hashlib"):
            assert not hasattr(facade, module_attr)

    @pytest.mark.parametrize(
        "source",
        [
            "x = base64.b64encode.__globals__",
            "x = hashlib.sha256.__self__",
            "x = hmac.new(b'k', b'm', 'sha256')._inner",
        ],
    )
    def test_underscore_escapes_rejected(self, source):
        assert validate_script(source)
