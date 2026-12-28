"""What an app implements and declares to add CAPTCHA to a site."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, ClassVar


class Mode(StrEnum):
    """When a place asks for a CAPTCHA."""

    NEVER = "never"
    ALWAYS = "always"
    AFTER_FAILURES = "after_failures"  # failed sign-ins (grunt.captcha.failures)
    AS_ASKED = "as_asked"  # the form's own flag decides


class Verdict(StrEnum):
    """What a provider says about a token. An outage is not a refusal."""

    PASSED = "passed"
    REFUSED = "refused"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class Place:
    """An action that can ask for a CAPTCHA first."""

    name: str
    label: str
    modes: tuple[Mode, ...]
    default: Mode
    #: Let the visitor through while the provider is down. For sign-in only:
    #: refusing there locks out the administrator who could fix it.
    pass_when_unavailable: bool = False


class CaptchaProvider:
    """Base class of a CAPTCHA provider."""

    name: ClassVar[str]
    label: ClassVar[str]
    #: Settings it cannot work without (e.g. ``("site_key", "secret_key")``).
    needs: ClassVar[tuple[str, ...]] = ()
    #: URL of its browser module, which exports ``mount(element, options)``.
    module: ClassVar[str]
    #: Other sites the module loads from (``https://js.example.com``): what the
    #: site's Content-Security-Policy has to allow.
    origins: ClassVar[tuple[str, ...]] = ()

    def __init__(self, settings: Mapping[str, str] | None = None) -> None:
        #: Values of ``needs``, handed over by the policy.
        self.settings: Mapping[str, str] = settings or {}

    async def options(self, place: str) -> dict[str, Any]:
        """Public options for ``mount`` - the browser sees them."""
        return {}

    async def verify(self, token: str, ip: str | None, place: str) -> Verdict:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class Rule:
    """What applies at a place on this site."""

    mode: Mode
    provider: CaptchaProvider
    max_failures: int = 3


class CaptchaPolicy:
    """The site's settings, as an app keeps them."""

    async def rule(self, place: Place) -> Rule | None:
        """The rule for *place*; ``None`` - CAPTCHA is off.

        Read settings with ``grunt.db.get_cached_doc`` / ``get_single_value``:
        they use a session of their own. A failed query in the request's session
        would abort its transaction on PostgreSQL, and the sign-in with it.
        """
        raise NotImplementedError

    async def disable(self) -> None:
        """Switch CAPTCHA off on this site (``grunt captcha disable``)."""
        raise NotImplementedError
