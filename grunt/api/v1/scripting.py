"""Scripting whitelisted methods."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from grunt.api.context import whitelist
from grunt.auth.current import acting_user
from grunt.config import settings
from grunt.errors import throw, too_many_requests
from grunt.i18n import _
from grunt.local import require_session
from grunt.middleware.rate_limit import FixedWindowCounter
from grunt.scripting.client_script import get_client_scripts as _get
from grunt.scripting.server_script import server_script_runner

# The scripts' own limits (``ServerScript.rate_limit``), per method and user.
_script_limits = FixedWindowCounter(60)


@whitelist(method="GET")
async def get_client_scripts(doctype: str) -> list[dict[str, Any]]:
    """Return all enabled client scripts for a DocType."""
    return await _get(require_session(), doctype)


async def load_api_script(session: AsyncSession, method: str) -> dict[str, Any] | None:
    """The enabled Server Script of type API (or file script) answering *method*."""
    return await server_script_runner.load_api_script(session, method)


async def run_server_script(
    method: str, params: dict[str, Any] | None = None, *, script: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Execute the Server Script of type API answering *method* - the dispatcher
    reaches it at ``/api/v1/method/<api_method>`` with its own ``http_method``."""
    session = require_session()
    if script is None:
        script = await load_api_script(session, method)
    if not script:
        throw(_("API method “%(method)s” not found") % {"method": method}, "NOT_FOUND")

    user = acting_user()
    limit = int(script.get("rate_limit") or 0)
    if limit > 0 and getattr(settings, "rate_limit_enabled", True):
        allowed, _left, reset_in = await _script_limits.check(f"script:{method}:{user.name}", limit)
        if not allowed:
            raise too_many_requests(headers={"Retry-After": str(reset_in)})

    result = await server_script_runner.execute(
        script["script"],
        session=session,
        extra_context={"params": params or {}},
        trusted=script.get("trusted", False),
        user=user.name,
        user_roles=user.role_names,
    )

    if not result.success:
        throw(result.error or "Unknown error in server script", "SCRIPT_ERROR")

    return {"response": result.response, "output": result.output}
