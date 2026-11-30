"""Tests for the scripting module — Server Script sandbox and Client Script loading."""

import pytest

from grunt.errors import ApplicationError
from grunt.scripting.safe_globals import build_safe_globals, validate_script
from grunt.scripting.server_script import ScriptResult, ServerScriptRunner

# ── Safe globals tests ───────────────────────────────────────────────────


class TestBuildSafeGlobals:
    def test_has_builtins(self):
        g = build_safe_globals()
        builtins = g["__builtins__"]
        assert builtins["len"] is len
        assert builtins["int"] is int
        assert builtins["True"] is True

    def test_no_import(self):
        g = build_safe_globals()
        assert "__import__" not in g["__builtins__"]

    def test_has_datetime(self):
        from datetime import datetime

        g = build_safe_globals()
        assert g["__builtins__"]["datetime"] is datetime

    def test_has_json(self):
        # A narrow facade, NOT the live module: a live module object would let
        # restricted code traverse public attributes to os (see safe_globals).
        g = build_safe_globals()
        json_ns = g["__builtins__"]["json"]
        assert json_ns.loads('{"a": 1}') == {"a": 1}
        assert json_ns.dumps({"a": 1}) == '{"a": 1}'
        assert json_ns.JSONDecodeError is not None

    def test_extra_injected(self):
        g = build_safe_globals(extra={"doc": {"name": "TEST"}})
        assert g["doc"]["name"] == "TEST"


class TestValidateScript:
    """validate_script() is now a real AST-level check (RestrictedPython),
    tied to exactly what execute() runs — see safe_globals.py's module
    docstring and tests/unit/test_scripting_sandbox.py for why the previous
    text-substring blocklist it replaced wasn't a real security boundary.
    """

    def test_valid_script(self):
        errors = validate_script("x = 1 + 2\nresult = x * 3")
        assert errors == []

    def test_syntax_error(self):
        errors = validate_script("def foo(:\n  pass")
        assert len(errors) == 1
        assert "SyntaxError" in errors[0]

    def test_dunder_attribute_access_blocked(self):
        """The actual security boundary: no identifier/attribute may start
        with "_" — this is what makes __class__/__subclasses__-style
        sandbox escapes fail to compile at all (see test_scripting_sandbox.py).
        """
        errors = validate_script("x = ().__class__")
        assert errors
        assert any("__class__" in e for e in errors)

    def test_import_not_a_validation_error(self):
        """`import os` is not itself unsafe syntax — RestrictedPython lets it
        compile — the actual protection is that `__import__` is never in the
        builtins execute() runs with, so it fails at *runtime* instead (see
        TestServerScriptExecute.test_blocked_script_rejected below).
        """
        assert validate_script("import os") == []

    def test_eval_call_blocked(self):
        """RestrictedPython special-cases eval()/exec() calls specifically —
        blocked at validation time, same as before, just for a real reason.
        """
        errors = validate_script("eval('1+1')")
        assert errors
        assert any("eval" in e.lower() for e in errors)


# ── ServerScriptRunner.execute tests ─────────────────────────────────────


class TestServerScriptExecute:
    def setup_method(self):
        self.runner = ServerScriptRunner()

    @pytest.mark.asyncio
    async def test_simple_script(self):
        result = await self.runner.execute("x = 1 + 2")
        assert result.success is True
        assert result.error == ""

    @pytest.mark.asyncio
    async def test_script_with_doc(self):
        result = await self.runner.execute(
            "grunt.response = {'total': doc['qty'] * doc['rate']}",
            doc={"qty": 5, "rate": 100},
        )
        assert result.success is True
        assert result.response["total"] == 500

    @pytest.mark.asyncio
    async def test_script_output_capture(self):
        result = await self.runner.execute('print("hello world")')
        assert result.success is True
        assert "hello world" in result.output

    @pytest.mark.asyncio
    async def test_grunt_log_captured(self):
        """grunt.log() is a host method calling real print(), separate from
        the script's own print() (routed through RestrictedPython's _print_
        collector, never touching sys.stdout) — both must land in `output`.
        """
        result = await self.runner.execute('grunt.log("from grunt.log")\nprint("from print")')
        assert result.success is True
        assert "from grunt.log" in result.output
        assert "from print" in result.output

    @pytest.mark.asyncio
    async def test_script_throw(self):
        result = await self.runner.execute('grunt.throw("not allowed")')
        assert result.success is False
        assert "not allowed" in result.error

    @pytest.mark.asyncio
    async def test_script_runtime_error(self):
        result = await self.runner.execute("x = 1 / 0")
        assert result.success is False
        assert "ZeroDivisionError" in result.error

    @pytest.mark.asyncio
    async def test_script_name_error(self):
        """Accessing undefined names raises an error (os. is blocked by validator)."""
        result = await self.runner.execute("os.system('ls')")
        assert result.success is False
        assert "os" in result.error.lower()

    @pytest.mark.asyncio
    async def test_blocked_script_rejected(self):
        result = await self.runner.execute("import os\nos.system('ls')")
        assert result.success is False
        assert "import" in result.error.lower() or "заборонено" in result.error.lower()

    @pytest.mark.asyncio
    async def test_script_can_use_datetime(self):
        result = await self.runner.execute("grunt.response = {'year': datetime.now().year}")
        assert result.success is True
        from datetime import datetime

        assert result.response["year"] == datetime.now().year

    @pytest.mark.asyncio
    async def test_script_can_use_json(self):
        result = await self.runner.execute("grunt.response = json.loads('{\"a\": 1}')")
        assert result.success is True
        assert result.response == {"a": 1}

    @pytest.mark.asyncio
    async def test_script_can_use_math(self):
        result = await self.runner.execute("grunt.response = {'pi': round(math.pi, 2)}")
        assert result.success is True
        assert result.response["pi"] == 3.14

    @pytest.mark.asyncio
    async def test_script_can_use_re(self):
        result = await self.runner.execute(
            "grunt.response = {'match': bool(re.match(r'^INV-', 'INV-001'))}"
        )
        assert result.success is True
        assert result.response["match"] is True

    @pytest.mark.asyncio
    async def test_script_extra_context(self):
        result = await self.runner.execute(
            "grunt.response = {'sum': params['a'] + params['b']}",
            extra_context={"params": {"a": 3, "b": 7}},
        )
        assert result.success is True
        assert result.response["sum"] == 10

    @pytest.mark.asyncio
    async def test_script_flags(self):
        result = await self.runner.execute(
            "grunt.flags['skip_email'] = True\ngrunt.response = {'flags': dict(grunt.flags)}"
        )
        assert result.success is True
        assert result.response["flags"]["skip_email"] is True

    @pytest.mark.asyncio
    async def test_doc_mutation(self):
        """Scripts can modify doc dict."""
        doc = {"status": "Draft", "amount": 100}
        result = await self.runner.execute(
            "doc['status'] = 'Validated'\ndoc['tax'] = doc['amount'] * 0.2",
            doc=doc,
        )
        assert result.success is True
        assert doc["status"] == "Validated"
        assert doc["tax"] == 20.0


class TestScriptResult:
    def test_success_result(self):
        r = ScriptResult(success=True, output="ok", response={"x": 1})
        assert r.success is True
        assert r.output == "ok"
        assert r.response == {"x": 1}
        assert r.error == ""

    def test_error_result(self):
        r = ScriptResult(success=False, error="boom")
        assert r.success is False
        assert r.error == "boom"
        assert r.response == {}


# ── API script rate limit ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_api_script_rate_limit(ctx, monkeypatch):
    """``ServerScript.rate_limit`` - requests per minute per user; 0 - none of its own."""
    from grunt.api.v1 import scripting
    from grunt.errors import APIError
    from grunt.middleware import rate_limit

    monkeypatch.setattr(rate_limit.shared, "get", lambda: None)  # in memory
    monkeypatch.setattr(scripting, "_script_limits", rate_limit.FixedWindowCounter(60))
    monkeypatch.setattr(scripting.settings, "rate_limit_enabled", True)
    for method, limit in (("limited_ping", 2), ("free_ping", 0)):
        await ctx.new_doc(
            "ServerScript",
            {
                "script_type": "API",
                "api_method": method,
                "script": "grunt.response = {'pong': True}",
                "rate_limit": limit,
            },
        )

    for _ in range(2):
        assert (await scripting.run_server_script("limited_ping"))["response"] == {"pong": True}
    with pytest.raises(APIError) as exc:
        await scripting.run_server_script("limited_ping")
    assert exc.value.status_code == 429
    assert exc.value.headers and int(exc.value.headers["Retry-After"]) <= 60

    for _ in range(5):
        await scripting.run_server_script("free_ping")

    # The site switch turns the scripts' limits off too.
    monkeypatch.setattr(scripting.settings, "rate_limit_enabled", False)
    await scripting.run_server_script("limited_ping")


# ── Document writes from scripts ─────────────────────────────────────────


async def _doc_event_script(ctx, event: str, script: str) -> None:
    await ctx.new_doc(
        "ServerScript",
        {"script_type": "DocType Event", "ref_doctype": "ToDo", "event": event, "script": script},
    )


async def _api_script(ctx, method: str, script: str) -> dict:
    from grunt.api.v1 import scripting

    await ctx.new_doc(
        "ServerScript", {"script_type": "API", "api_method": method, "script": script}
    )
    return await scripting.run_server_script(method)


@pytest.mark.asyncio
async def test_script_save_doc_goes_through_the_document_pipeline(ctx):
    """``grunt.save_doc`` is a real save: events, Version, validation (#315)."""
    await _doc_event_script(
        ctx,
        "after_save",
        'if doc.get("status") == "Closed":\n'
        '    grunt.new_doc("ToDo", {"description": "closed " + doc["name"]})',
    )
    todo = await ctx.new_doc("ToDo", {"description": "x"})

    result = await _api_script(
        ctx,
        "close_todo",
        f'grunt.response = grunt.save_doc("ToDo", "{todo.name}", {{"status": "Closed"}})',
    )
    assert result["response"]["status"] == "Closed"
    assert await ctx.db.exists("ToDo", {"description": f"closed {todo.name}"})
    assert await ctx.db.exists("DocVersion", {"ref_doctype": "ToDo", "doc_id": todo.name})

    # Field validation applies: description is required.
    with pytest.raises(ApplicationError, match="description"):
        await _api_script(
            ctx, "bad_todo", f'grunt.save_doc("ToDo", "{todo.name}", {{"description": ""}})'
        )
    assert await ctx.db.get_value("ToDo", todo.name, "description") == "x"


@pytest.mark.asyncio
async def test_script_delete_doc_fires_delete_events(ctx):
    await _doc_event_script(
        ctx, "after_delete", 'grunt.new_doc("ToDo", {"description": "gone " + doc["name"]})'
    )
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await _api_script(ctx, "drop_todo", f'grunt.delete_doc("ToDo", "{todo.name}")')
    assert not await ctx.db.exists("ToDo", todo.name)
    assert await ctx.db.exists("ToDo", {"description": f"gone {todo.name}"})


@pytest.mark.asyncio
async def test_script_saving_its_own_document_stops_at_the_depth_limit(ctx):
    from grunt.scripting.server_script import MAX_SCRIPT_DEPTH

    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await _doc_event_script(
        ctx,
        "after_save",
        'grunt.save_doc("ToDo", doc["name"], {"description": doc["description"] + "+"})',
    )
    await ctx.save_doc("ToDo", todo.name, {"priority": "High"})
    description = await ctx.db.get_value("ToDo", todo.name, "description")
    assert description == "x" + "+" * MAX_SCRIPT_DEPTH


@pytest.mark.asyncio
async def test_scheduled_script_writes_as_the_system(ctx, monkeypatch):
    """A "Scheduler Event" script has no user of its own: its writes go
    through the pipeline as the system."""
    from contextlib import asynccontextmanager

    from grunt.db import session as db_session
    from grunt.local import _user_ctx
    from grunt.tasks.scheduler import run_scheduled_script

    @asynccontextmanager
    async def same_session():
        yield ctx.db._session()

    monkeypatch.setattr(db_session, "async_session_factory", same_session)
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    token = _user_ctx.set(None)  # the scheduler has no user
    try:
        await run_scheduled_script(
            "close", f'grunt.save_doc("ToDo", "{todo.name}", {{"status": "Closed"}})'
        )
    finally:
        _user_ctx.reset(token)
    assert await ctx.db.get_value("ToDo", todo.name, "status") == "Closed"


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["validate", "before_insert", "before_save"])
async def test_script_throw_refuses_the_insert(ctx, event):
    """A ``validate`` / ``before_*`` script rejects the write with its message (#377)."""
    from fastapi import HTTPException

    await _doc_event_script(
        ctx, event, 'if doc.get("priority") == "High":\n    grunt.throw("No high priority")'
    )
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("ToDo", {"description": "x", "priority": "High"})
    assert exc.value.status_code == 422
    assert "No high priority" in str(exc.value.detail)
    assert not await ctx.db.exists("ToDo", {"description": "x"})
    assert await ctx.new_doc("ToDo", {"description": "y", "priority": "Low"})


@pytest.mark.asyncio
async def test_script_throw_refuses_the_update_and_delete(ctx):
    from fastapi import HTTPException

    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await _doc_event_script(
        ctx, "before_save", 'if doc["status"] == "Closed":\n    grunt.throw("Not yet")'
    )
    await _doc_event_script(ctx, "before_delete", 'grunt.throw("Keep it")')
    with pytest.raises(HTTPException, match="Not yet"):
        await ctx.save_doc("ToDo", todo.name, {"status": "Closed"})
    assert await ctx.db.get_value("ToDo", todo.name, "status") != "Closed"
    with pytest.raises(HTTPException, match="Keep it"):
        await ctx.delete_doc("ToDo", todo.name)
    assert await ctx.db.exists("ToDo", todo.name)


@pytest.mark.asyncio
async def test_script_error_refuses_the_write_and_names_the_script(ctx):
    from fastapi import HTTPException

    await _doc_event_script(ctx, "validate", "x = 1 / 0")
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("ToDo", {"description": "x"})
    assert exc.value.status_code == 422
    assert "ZeroDivisionError" in str(exc.value.detail)
    assert not await ctx.db.exists("ToDo", {"description": "x"})


@pytest.mark.asyncio
async def test_before_save_script_changes_the_stored_document(ctx):
    """The script sees the whole document about to be stored, not a copy of the payload."""
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await _doc_event_script(ctx, "before_save", 'doc["description"] = doc["description"] + "!"')
    await ctx.save_doc("ToDo", todo.name, {"priority": "High"})
    assert await ctx.db.get_value("ToDo", todo.name, "description") == "x!"


@pytest.mark.asyncio
async def test_after_save_script_error_does_not_undo_the_write(ctx):
    await _doc_event_script(ctx, "after_save", 'grunt.throw("too late")')
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    assert await ctx.db.exists("ToDo", todo.name)
