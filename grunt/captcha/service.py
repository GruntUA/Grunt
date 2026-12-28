"""Ask for a CAPTCHA before an action, and describe the widget to a page."""

from typing import Any

from starlette.requests import Request

from grunt.auth.doctypes.UserSession.user_session import client_ip
from grunt.captcha import failures
from grunt.captcha.base import Mode, Place, Rule, Verdict
from grunt.captcha.registry import captcha_registry
from grunt.errors import APIError
from grunt.i18n import _
from grunt.log import log

TOKEN_HEADER = "X-Captcha-Token"  # API calls
TOKEN_FIELD = "captcha_token"  # forms of server-rendered pages


async def _rule(place: Place, wanted: bool) -> Rule | None:
    """The rule in force at *place*; ``None`` - it does not ask."""
    policy = captcha_registry.policy()
    rule = await policy.rule(place) if policy else None
    if rule is None or rule.mode is Mode.NEVER:
        return None
    return None if rule.mode is Mode.AS_ASKED and not wanted else rule


async def require_captcha(
    place: str,
    request: Request | None,
    *,
    token: str | None = None,
    identity: str | None = None,
    wanted: bool = True,
) -> None:
    """Pass, or refuse the action with a ``CAPTCHA_*`` error.

    *token* - from the form (``TOKEN_FIELD``); by default the ``X-Captcha-Token``
    header. *identity* - the address typed, for ``after_failures``. *wanted* -
    the form's own flag, for ``as_asked``. A call from code (no request) passes.
    """
    if request is None:
        return
    at = captcha_registry.place(place)
    ip = None
    verdict: Verdict | None = None  # None - the visitor brought no token
    try:
        rule = await _rule(at, wanted)
        if rule is None:
            return
        ip = client_ip(request)
        if rule.mode is Mode.AFTER_FAILURES and not await failures.reached(
            identity, ip, rule.max_failures
        ):
            return
        token = token or request.headers.get(TOKEN_HEADER)
        if token:
            verdict = await rule.provider.verify(token, ip, place)
    except Exception:  # an APIError too: reading a missing settings DocType raises one
        log.exception("captcha.check_failed", place=place)
        verdict = Verdict.UNAVAILABLE

    if verdict is Verdict.PASSED:
        return
    if verdict is None:
        raise _error(
            403, "CAPTCHA_REQUIRED", _("Confirm that you are not a robot and try again"), place
        )
    if verdict is Verdict.REFUSED:
        raise _error(
            403,
            "CAPTCHA_FAILED",
            _("Could not confirm that you are not a robot. Try again."),
            place,
        )
    if at.pass_when_unavailable:
        log.error("captcha.unavailable_let_through", place=place, ip=ip)
        return
    raise _error(
        503, "CAPTCHA_UNAVAILABLE", _("The robot check is unavailable. Try again later."), place
    )


def _error(status: int, code: str, message: str, place: str) -> APIError:
    return APIError(status, code, message, details=[{"place": place}])


async def captcha_widget(place: str, *, wanted: bool = True) -> dict[str, Any] | None:
    """What a page needs to show the widget; ``None`` - nothing to show.

    ``required`` is off where the CAPTCHA comes only after failures: the page
    waits for ``CAPTCHA_REQUIRED``. ``module`` is ``None`` when the provider or
    the settings are broken: the page still opens and says so.
    """
    at = captcha_registry.place(place)
    # Until the rule is known: where an outage lets through, there is nothing to show.
    required = not at.pass_when_unavailable
    try:
        rule = await _rule(at, wanted)
        if rule is None:
            return None
        required = rule.mode is not Mode.AFTER_FAILURES
        return {
            "place": place,
            "provider": rule.provider.name,
            "module": rule.provider.module,
            "options": await rule.provider.options(place),
            "required": required,
        }
    except Exception:
        log.exception("captcha.widget_failed", place=place)
        return {
            "place": place,
            "provider": None,
            "module": None,
            "options": {},
            "required": required,
        }
