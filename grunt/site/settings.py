"""The site's rounding method, for the value coercion of a save.

Coercion is sync and sits below the settings, so it reads
:func:`grunt.utils.numbers.site_rounding`; the write paths call
:func:`load_site_rounding` first to keep it current. The settings themselves
are read like any document: ``await SystemSettings.get_cached()`` or
``await grunt.db.get_single_value("SystemSettings", field, default)``.
"""

from grunt.db.api import GruntDB
from grunt.site.manager import current_site
from grunt.utils.numbers import set_site_rounding

_db = GruntDB()  # stateless: reads through the context's session


async def load_site_rounding() -> None:
    """Remember the current site's ``rounding_method`` (from the cached settings)."""
    method = await _db.get_single_value("SystemSettings", "rounding_method")
    set_site_rounding(current_site.get(), method)
