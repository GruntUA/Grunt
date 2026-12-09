"""Public site configuration - the handful of SystemSettings values the SPA
needs before (and without) authentication: branding, locale, date/time
presentation, whether self-registration is open.

Call via: /api/v1/method/grunt.api.v1.site_config.get_public_config
"""

from typing import Any

from grunt.api.context import whitelist
from grunt.i18n import translation_service
from grunt.i18n.service import normalize_lang
from grunt.site.doctypes.SystemSettings.system_settings import SystemSettings


@whitelist(method="GET", allow_guest=True)
async def get_public_config() -> dict[str, Any]:
    """Return the non-sensitive SystemSettings values consumed by the frontend.

    ``languages`` is the UI language switcher's list (``[{code, name}]``) -
    every locale with a translation catalog, named in its own language.
    """
    s = await SystemSettings.get_cached()
    return {
        "app_name": s.app_name or "Ґрунт",
        "app_logo": s.app_logo or "",
        "language": normalize_lang(s.language) or translation_service.default_lang(),
        "languages": [
            {"code": c, "name": translation_service.language_name(c)}
            for c in translation_service.ui_languages()
        ],
        "timezone": s.timezone or "",
        "date_format": s.date_format or "dd.mm.yyyy",
        # The form rounds like the server does (frontend/src/core/numbers.ts).
        "rounding_method": s.rounding_method or "Half up",
        "allow_user_registration": bool(s.allow_user_registration),
        # SSO only: the sign-in page hides the password form (grunt.auth.login_policy).
        "password_login": not s.disable_password_login,
    }
