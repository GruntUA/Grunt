"""The widget for pages of the SPA, which a visitor opens before signing in.

Call via: /api/v1/method/grunt.captcha.api.get_widget
"""

from typing import Any

from grunt.api.context import whitelist
from grunt.captcha.service import captcha_widget
from grunt.errors import throw
from grunt.i18n import _


@whitelist(method="GET", allow_guest=True)
async def get_widget(place: str) -> dict[str, Any] | None:
    """What to show at *place*; ``None`` - no CAPTCHA there."""
    try:
        return await captcha_widget(place)
    except KeyError:
        throw(_("Not found"), "NOT_FOUND")
