import functools
import importlib
import inspect
import json
import types
import typing
from inspect import iscoroutinefunction
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.api.arguments import check_arguments
from grunt.api.method_roots import is_method_path
from grunt.auth.current import user_context
from grunt.auth.dependencies import _oauth2_scheme_optional, note_user, optional_user
from grunt.auth.dependencies import current_user as get_current_user
from grunt.db.session import get_engine as get_engine_dep
from grunt.db.session import get_session
from grunt.i18n import _
from grunt.log import log
lazy from grunt.api.v1.scripting import load_api_script, run_server_script
lazy from grunt.auth.session_cookie import cookie_user
lazy from grunt.document.base import Document
lazy from grunt.errors import APIError, forbidden, not_found
lazy from grunt.permissions.perms import user_landing
lazy from grunt.storage.signing import sign_authorized_file_urls

router = APIRouter()


_STRING_ANNOTATIONS = {"str", "str | None", "None | str", "Optional[str]"}


def _is_string(annotation: Any) -> bool:
    """``str`` or ``str | None`` - live or, under ``from __future__ import
    annotations``, as text."""
    if annotation is str:
        return True
    if isinstance(annotation, str):
        return annotation.replace("typing.", "") in _STRING_ANNOTATIONS
    args = typing.get_args(annotation)
    return typing.get_origin(annotation) in (typing.Union, types.UnionType) and (
        str in args and all(a in (str, type(None)) for a in args)
    )


def _string_params(method: Any) -> set[str]:
    """Names of the method's parameters annotated as ``str`` (or ``str | None``).

    Query params are strings; the coercion below turns ``"123"`` into an int
    and ``'{"a": 1}'`` into a dict, which breaks a method that asked for a
    string (a Link search for a numeric term, filters it decodes itself). Such
    params keep their raw value.
    """
    try:
        params = inspect.signature(method).parameters.values()
    except TypeError, ValueError:
        return set()
    return {p.name for p in params if _is_string(p.annotation)}


def _process_params(params: dict[str, str], method: Any = None) -> dict[str, Any]:
    """Parse JSON strings and convert numeric/bool types in parameters."""
    string_params = _string_params(method) if method is not None else set()

    args = {}
    for key, val in params.items():
        if key in string_params:
            args[key] = val
            continue

        if val.startswith(("{", "[")):
            try:
                args[key] = json.loads(val)
                continue
            except Exception:
                # Looked JSON-ish but wasn't - fall through and keep it as a
                # plain string below. Routine, not an error: debug, not exception.
                log.debug("method.param_not_json", key=key)

        if val.isdigit():
            args[key] = int(val)
        elif val.lower() == "true":
            args[key] = True
        elif val.lower() == "false":
            args[key] = False
        else:
            args[key] = val
    return args


def _accepted_query_params(args: dict[str, str], method: Any) -> dict[str, str]:
    """Of the raw query-string *args*, those *method* takes (all, if it takes ``**kwargs``).

    A link out in the world gains parameters the method never asked for -
    ``utm_source`` from a newsletter, a crawler's own - and they used to end
    the call in a ``TypeError`` (500). They are dropped. A link HTML-escaped
    twice brings ``&amp;w=1`` here as ``amp;w``: that is ``w``. Runs before
    :func:`_process_params`, so a repaired name keeps the rules of its
    parameter (a ``str`` one stays the raw text).
    """
    try:
        params = inspect.signature(method).parameters
    except TypeError, ValueError:
        return args
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return args
    accepted: dict[str, str] = {}
    for key, value in args.items():
        if key not in params and key.startswith("amp;") and key[4:] in params:
            key = key[4:]
        if key in params:
            accepted.setdefault(key, value)
        else:
            log.debug("method.unknown_query_param", key=key)
    return accepted


def _unknown_args(args: dict[str, Any], sig: inspect.Signature) -> list[str]:
    """Names in *args* the method has no parameter for (none if it takes ``**kwargs``)."""
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return []
    return sorted(k for k in args if k not in sig.parameters)


def _documents_as_dicts(value: Any) -> Any:
    """Replace every controller in *value* with its JSON (``doc.as_dict()``).

    A whitelisted method may return a ``Document`` - alone or inside a dict /
    list - instead of calling ``as_dict()`` itself. Encoded as a plain object,
    a controller would ship its internals (``user`` with its secrets,
    ``session``, ``doc_before_save``…) under ``data`` instead of its fields.
    Containers are rebuilt only where a controller sits.
    """
    if isinstance(value, Document):
        return value.as_dict()
    if isinstance(value, dict):
        changed = {k: v2 for k, v in value.items() if (v2 := _documents_as_dicts(v)) is not v}
        return {**value, **changed} if changed else value
    if isinstance(value, list | tuple):
        items = [_documents_as_dicts(v) for v in value]
        return items if any(a is not b for a, b in zip(items, value, strict=True)) else value
    return value


def _mentions_document(annotation: Any) -> bool:
    if inspect.isclass(annotation) and issubclass(annotation, Document):
        return True
    return any(_mentions_document(a) for a in typing.get_args(annotation))


@functools.lru_cache(maxsize=4096)  # bounded: a Server Script is a new function every call
def server_only_params(method: Any) -> frozenset[str]:
    """Parameters typed as a controller (``user: User | None = None``).

    They are for Python callers, who hand over a loaded ``Document``; a request
    can only send JSON, which would reach the method as a dict posing as one.
    The dispatcher refuses them (and `grunt app types` leaves them out).
    """
    try:
        hints = typing.get_type_hints(inspect.unwrap(method))
    except Exception:
        return frozenset()
    return frozenset(n for n, a in hints.items() if n != "return" and _mentions_document(a))


def get_whitelisted_method(method_path: str) -> Any:
    """The whitelisted method at *method_path*; 404 if there is none."""
    method = find_whitelisted_method(method_path)
    if method is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_("Method %(method_path)s not found") % {"method_path": method_path},
        )
    return method


def find_whitelisted_method(method_path: str) -> Any:
    """Dynamically import a method and check if it is whitelisted (None if
    nothing is at *method_path*; 403 if what is there is not whitelisted).

    Supports:
    - module.function
    - module.Class.static_method

    Only under the framework and the loaded apps (:mod:`grunt.api.method_roots`):
    looking for a method imports its module.
    """
    if not is_method_path(method_path):
        return None
    parts = method_path.split(".")
    method = None

    # Try different module/attribute splits
    # e.g. grunt.core.doctypes.file.file.File.upload
    # -> try importing grunt.core.doctypes.file.file
    # -> then getattr(File), then getattr(upload)
    for i in range(len(parts) - 1, 0, -1):
        mod_path = ".".join(parts[:i])
        attr_path = parts[i:]
        try:
            module = importlib.import_module(mod_path)
            obj = module
            for attr in attr_path:
                obj = getattr(obj, attr)
            method = obj  # only assign when all attrs resolved successfully
            break
        except ImportError, AttributeError:
            continue

    if not method:
        return None

    # Check if method is whitelisted
    is_whitelisted = getattr(method, "_whitelisted", False)
    if not is_whitelisted:
        log.warning("method.not_whitelisted", method_path=method_path)

        raise forbidden(
            _("Method %(method_path)s is not whitelisted") % {"method_path": method_path}
        )

    return method


async def _invoke_with_context(
    method: Any,
    args: dict[str, Any],
    request: Request,
    response: Response,
    session: AsyncSession,
    engine: AsyncEngine,
    token: str | None,
):
    """Set grunt context and call the method."""
    allow_guest = getattr(method, "_allow_guest", False)
    # Only a read: the cookie also rides along on requests other sites trigger.
    by_cookie = getattr(method, "_session_cookie", False) and request.method in ("GET", "HEAD")

    # Authenticate user manually using the core logic but passing the token

    user = None
    try:
        if allow_guest or (by_cookie and not token):
            user = await optional_user(request=request, token=token, session=session)
        else:
            user = await get_current_user(request=request, token=token, session=session)
    except HTTPException:
        if not allow_guest:
            raise
    if user is None and by_cookie:
        async with user_context(session, engine):
            user = await cookie_user(request)
        note_user(request, user)
        if user is None and not allow_guest:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail=_("Authentication required")
            )

    # Activate context
    async with user_context(session, engine, user):
        # A website (site-only) user reaches only the methods meant for them.
        if (
            user is not None
            and not allow_guest
            and not getattr(method, "_portal", False)
            and (await user_landing(user.name)).site_only
        ):
            raise forbidden(_("This method is not available to website users"))

        # Validate required parameters
        # (@whitelist(roles=..., require=...) enforcement happens inside
        # `method` itself now - see grunt.api.context.whitelist - so it applies
        # uniformly whether `method` is called via this dispatcher or directly.)

        sig = inspect.signature(method)

        if forged := sorted(server_only_params(method) & args.keys()):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=_("Parameters %(items)s cannot be passed in a request")
                % {"items": ", ".join(forged)},
            )

        # Methods reached through this dispatcher are called with kwargs only, so
        # a ``request: Request`` parameter never gets FastAPI's native injection.
        # Supply the raw request for methods that ask for it (e.g. building
        # absolute links from the caller's real Host behind a proxy), and the
        # response for those that set cookies on it (the session endpoints).
        # Always the server's own: ``?request=x`` must not replace them.
        if "request" in sig.parameters:
            args["request"] = request
        if "response" in sig.parameters:
            args["response"] = response

        if unknown := _unknown_args(args, sig):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=_("Unknown parameters: %(items)s") % {"items": ", ".join(unknown)},
            )

        missing = [
            p.name
            for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
            and p.name not in args
        ]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=_("Missing required parameters: %(items)s") % {"items": ", ".join(missing)},
            )

        args = check_arguments(method, args)
        result = await method(**args) if iscoroutinefunction(method) else method(**args)
        # Sign file URLs the caller is authorized to read (never blanket-sign:
        # that turns any echoed field into a signing oracle). A Response is
        # returned verbatim - FileResponse/StreamingResponse, already signed.
        if isinstance(result, Response):
            return result
        result = _documents_as_dicts(result)
        # The signer walks dict/list/str. A method that returns some other
        # object (e.g. a Pydantic model) carrying a private-file URL would
        # otherwise ship it unsigned; reduce it to primitives first (the result
        # is JSON-serialised into the envelope below regardless).
        _walkable = (str, dict, list, tuple, bool, int, float)
        if result is not None and not isinstance(result, _walkable):
            result = jsonable_encoder(result)
        return await sign_authorized_file_urls(result, user.name if user is not None else None)


def _check_verb(verb: str, declared: tuple[str, ...]) -> None:
    """405 unless the method declares *verb* - before auth and before it runs."""
    if verb not in declared:
        allow = ", ".join(declared)
        raise APIError(
            status.HTTP_405_METHOD_NOT_ALLOWED,
            "METHOD_NOT_ALLOWED",
            _("Call this method with %(method)s") % {"method": allow},
            headers={"Allow": allow},
        )


async def _request_args(request: Request, verb: str, method: Any) -> dict[str, Any]:
    """The call's arguments: the query string (complex values as JSON) and, for
    POST/PUT, the JSON or form body on top."""
    args = _process_params(_accepted_query_params(dict(request.query_params), method), method)
    if verb not in ("POST", "PUT"):
        return args
    try:
        body = await request.json()
        if isinstance(body, dict):
            args.update(body)
    except Exception:
        try:
            form_data = await request.form()
            args.update(dict(form_data))
        except Exception:
            # No JSON body and no form body - a call without arguments.
            log.debug("method.no_body_or_form", path=request.url.path)
    return args


def _script_method(path: str, script: dict[str, Any]) -> Any:
    """A Server Script of type API as a callable the dispatcher runs like a method."""

    async def run(**params: Any) -> dict[str, Any]:
        return await run_server_script(path, params, script=script)

    run._portal = bool(script.get("portal"))  # type: ignore[attr-defined]  # its "Website users" box
    return run


@router.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "DELETE"])
async def run_method(
    path: str,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    engine: AsyncEngine = Depends(get_engine_dep),
    token: str | None = Depends(_oauth2_scheme_optional),
):
    """Run a whitelisted method - or a Server Script of type API - with the
    HTTP method it declares (``@whitelist(method=...)``, ``http_method``)."""
    verb = "GET" if request.method == "HEAD" else request.method
    method = find_whitelisted_method(path)
    if method is None:
        script = await load_api_script(session, path)
        if script is None:
            raise not_found(_("Method %(method_path)s not found") % {"method_path": path})
        _check_verb(verb, (script.get("http_method") or "POST",))
        method = _script_method(path, script)
    else:
        _check_verb(verb, method._http_methods)

    args = await _request_args(request, verb, method)
    result = await _invoke_with_context(method, args, request, response, session, engine, token)
    if isinstance(result, Response):
        return result

    return {"success": True, "data": result}
