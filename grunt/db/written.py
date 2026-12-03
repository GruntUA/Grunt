"""A document was written - tell the caches: :func:`written`.

Every write calls it once the store has it: the document lifecycle
(``insert`` / ``save`` / ``delete`` of a controller, whoever calls them) and the
raw ``grunt.db`` writes; the document API for its batch paths of its own (bulk
delete, rename). It drops the cached documents (:mod:`grunt.db.cached`) and
runs the listeners - the document API's list and document caches - so a write
made past the facade (``await doc.save()``) is seen as soon as one through it.
"""

from collections.abc import Awaitable, Callable, Iterable

from grunt.db.cached import forget_cached
from grunt.log import log

type Listener = Callable[[str, list[str] | None], Awaitable[None]]

_listeners: dict[str, Listener] = {}


def on_written(name: str, listener: Listener) -> None:
    """Call *listener(doctype, names)* after every write (*names* ``None`` - an
    unknown set of the DocType's documents). Registered again under the same
    *name* - replaced."""
    _listeners[name] = listener


async def written(doctype: str, names: str | Iterable[str | None] | None = None) -> None:
    """The documents *names* of *doctype* were written (``None`` - some of them,
    which is not known): drop what the caches keep of them."""
    if names is None:
        known = None
        forget_cached(doctype)
    else:
        known = [names] if isinstance(names, str) else [n for n in names if n]
        for name in known:
            forget_cached(doctype, name)
    for name, listener in list(_listeners.items()):
        try:
            await listener(doctype, known)
        except Exception as exc:  # noqa: BLE001 - a cache must not fail the write
            log.warning("written.listener_failed", listener=name, doctype=doctype, error=str(exc))
