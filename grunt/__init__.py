"""Ґрунт - Python Framework for Building CMS, ERP, and Business Apps.

One namespace for app code::

    import grunt

    @grunt.whitelist(method="POST")
    async def close(name: str) -> None:
        if not await grunt.db.exists("Invoice", name):
            grunt.throw("Invoice not found", code="NOT_FOUND")
        await grunt.save_doc("Invoice", name, {"status": "Closed"})

The request-scoped helpers are imported first: modules loaded while
``grunt.app`` initialises (document mixins and their ``@grunt.whitelist(...)``
decorators) see this package half-built, with those names already bound.
The document API is bound from the :class:`~grunt.app.GruntApp` singleton last.
"""

# isort: off
# `log` and `_` first: modules loaded below may already `from grunt import _, log`.
# `log` before `_`: importing grunt.i18n already pulls in grunt.metadata, whose
# `from grunt import log` would otherwise get the grunt.log *module*.
from grunt.log import log
from grunt.i18n import _
from grunt.api.context import get_engine, get_session, whitelist
from grunt.api.messages import msgprint
from grunt.errors import throw
from grunt.monitoring.error_log import record_error as log_error
from grunt.version import framework_version
from grunt.local import session_user
lazy from grunt.integrations.suggestions import (  # values from an outside system
    suggest_create,
    suggest_note,
    sweep_suggestions,
    sync_values,
)

from grunt.app import grunt as _app  # after the helpers above - see the module docstring
# isort: on

# Document & database API (grunt.document.api.documents, via GruntApp)
db = _app.db
query_cache = _app.query_cache
doc_cache = _app.doc_cache

context = _app.context
get_user = _app.get_user
system_context = _app.system_context
sudo = _app.sudo
bootstrap_context = _app.bootstrap_context
set_context = _app.set_context
reset_context = _app.reset_context

get_doc = _app.documents.get_doc
find_doc = _app.documents.find_doc
new_doc = _app.documents.new_doc
save_doc = _app.documents.save_doc
delete_doc = _app.documents.delete_doc
rename_doc = _app.documents.rename_doc
copy_doc = _app.documents.copy_doc
copy_data = _app.documents.copy_data
submit = _app.submit
get_list = _app.documents.get_list
count = _app.documents.count
aggregate = _app.documents.aggregate
exists = _app.documents.exists
get_value = _app.documents.get_value
get_cached_doc = _app.db.get_cached_doc
get_cached_value = _app.db.get_cached_value
set_value = _app.documents.set_value
bulk_insert = _app.documents.bulk_insert
bulk_update = _app.documents.bulk_update
bulk_delete_docs = _app.documents.bulk_delete_docs
get_meta = _app.get_meta
has_permission = _app.has_permission
has_perm = _app.has_perm

notify = _app.notify
publish = _app.publish
enqueue = _app.enqueue
enqueue_doc = _app.enqueue_doc
render_template = _app.render_template

__version__ = framework_version()

__all__ = [
    "__version__",
    "_",
    "aggregate",
    "bootstrap_context",
    "bulk_delete_docs",
    "bulk_insert",
    "bulk_update",
    "context",
    "copy_data",
    "copy_doc",
    "count",
    "db",
    "delete_doc",
    "doc_cache",
    "enqueue",
    "enqueue_doc",
    "exists",
    "find_doc",
    "get_cached_doc",
    "get_cached_value",
    "get_doc",
    "get_engine",
    "get_list",
    "get_meta",
    "get_session",
    "get_user",
    "session_user",
    "get_value",
    "has_perm",
    "has_permission",
    "log",
    "log_error",
    "msgprint",
    "new_doc",
    "notify",
    "publish",
    "query_cache",
    "rename_doc",
    "render_template",
    "reset_context",
    "save_doc",
    "set_context",
    "set_value",
    "submit",
    "suggest_create",
    "suggest_note",
    "sweep_suggestions",
    "sync_values",
    "system_context",
    "sudo",
    "throw",
    "whitelist",
]
