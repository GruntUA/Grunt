"""The site's rounding method, for the value coercion of a save, and the
site's clock (:func:`site_now`).

Coercion is sync and sits below the settings, so it reads
:func:`grunt.utils.numbers.site_rounding`; the write paths call
:func:`load_site_rounding` first to keep it current. The settings themselves
are read like any document: ``await SystemSettings.get_cached()`` or
``await grunt.db.get_single_value("SystemSettings", field, default)``.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from grunt.config import settings
from grunt.db.api import GruntDB
from grunt.site.manager import current_site
from grunt.utils.numbers import set_site_rounding

_db = GruntDB()  # stateless: reads through the context's session


async def load_site_rounding() -> None:
    """Remember the current site's ``rounding_method`` (from the cached settings)."""
    method = await _db.get_single_value("SystemSettings", "rounding_method")
    set_site_rounding(current_site.get(), method)


async def site_now() -> datetime:
    """Now in the site's time zone: ``SystemSettings.timezone``, else the
    configured default (also when the setting names an unknown zone)."""
    tz = await _db.get_single_value("SystemSettings", "timezone") or settings.default_timezone
    try:
        return datetime.now(ZoneInfo(str(tz)))
    except Exception:  # noqa: BLE001 - an unknown zone name falls back to the default
        return datetime.now(ZoneInfo(settings.default_timezone))
