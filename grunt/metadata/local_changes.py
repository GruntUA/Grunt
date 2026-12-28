"""What a site changed in its DocTypes, on top of the apps' files.

Saving a DocType changes the site only. Next to the definition the DocType table
keeps the ``base`` - what the files gave at the last sync; the difference
(:mod:`grunt.metadata.layers`) is the site's own. ``grunt migrate`` brings the
files' news in without losing it (:mod:`grunt.metadata.source_sync`); :func:`write_to_app`
writes chosen changes to the files, on any site - committing them is up to the
person; :func:`discard` drops them.

Access rules have a layer of their own (:mod:`grunt.metadata.permission_layers`);
here they are one change, ``permissions``.
"""

import keyword
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from grunt.errors import conflict, not_found, unprocessable
from grunt.i18n import _
from grunt.local import require_engine
from grunt.log import log
from grunt.metadata import store
from grunt.metadata.doctype import DocType
from grunt.metadata.layers import Change, diff, pick
from grunt.metadata.source_sync import read_source, take_source
from grunt.metadata.store import Base
from grunt.site.manager import site_cache_key, site_manager
from grunt.utils.files import restored_on_error
lazy from grunt.document.api import documents
lazy from grunt.metadata import scaffold
lazy from grunt.metadata.registry import doctype_registry

#: A name that becomes a folder and a Python class.
_MODULE = "module"  # the folder the files are in
_FILE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


@dataclass(frozen=True, slots=True)
class LocalChanges:
    app: str | None
    #: Not in any app's files - created on this site.
    is_new: bool
    changes: list[Change]
    #: Paths of *changes* the files changed too.
    conflicts: list[str]
    #: Paths of *changes* that may be old differences nobody made (``Base.unsure``).
    unsure: list[str] = field(default_factory=list)

    @property
    def by_default(self) -> list[str]:
        """The changes written when none are named."""
        return [c.path for c in self.changes if c.path not in self.unsure and c.path != _MODULE]


async def _stored(session: AsyncSession, name: str) -> DocType:
    definition = await store.get_definition(session, name)
    if definition is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": name})
    return DocType.model_validate(definition)


def _in_files(dt: DocType, base: Base | None) -> DocType | None:
    """*dt* as its files define it now; None - it has none. *base* - the last
    sync: the files are in its module, whatever the site made of it."""
    if base is not None:
        dt = dt.model_copy(update={_MODULE: base.definition[_MODULE]})
    if not _FILE_NAME.fullmatch(dt.name):
        return None
    folder = scaffold.find_doctype_dir(dt, app_name=dt.app or None)
    path = folder and folder / f"{dt.name}.json"
    if not path or not path.exists():
        return None
    try:
        return read_source(path, dt.app or "")
    except (OSError, ValueError) as e:  # a merge conflict left in the file
        raise conflict(
            _("Cannot read %(path)s: %(error)s") % {"path": path, "error": str(e).split("\n")[0]}
        ) from e


async def _base(session: AsyncSession, dt: DocType) -> Base | None:
    if base := await store.get_base(session, dt.name):
        return base
    # Synced before bases existed and not migrated since
    source = _in_files(dt, None)
    return source and Base(source.model_dump(mode="json"), [])


async def local_changes(session: AsyncSession, name: str) -> LocalChanges:
    """What the site changed in the DocType *name*."""
    dt = await _stored(session, name)
    base = await _base(session, dt)
    if base is None:
        return LocalChanges(dt.app, True, [], [])
    changes = diff(base.definition, dt.model_dump(mode="json"))
    flagged = {*base.conflicts, *(["permissions"] if dt.permissions_outdated else [])}
    return LocalChanges(
        dt.app,
        False,
        changes,
        conflicts=[c.path for c in changes if c.path in flagged],
        unsure=[c.path for c in changes if c.path in base.unsure],
    )


async def write_to_app(
    session: AsyncSession, name: str, paths: Collection[str] | None = None
) -> str:
    """Write the changes *paths* of the DocType *name* (``by_default`` when None)
    into the files of the apps they belong to; the rest stay the site's. A DocType
    not in the files yet is written whole. Returns the path of its JSON.

    Refused when the files changed since the last sync (they'd be overwritten)
    and when the chosen changes don't make a valid DocType."""
    dt = await _stored(session, name)
    _check_apps(dt)
    _check_file_names(dt)
    current = dt.model_dump(mode="json")
    base = await store.get_base(session, name)
    if _files_moved(dt, base):
        raise conflict(_("The app's files changed - run `grunt migrate` first"))
    if base is None:
        if paths is not None:
            raise unprocessable(
                _("DocType “%(doctype)s” is not in the app's files yet - it is written whole")
                % {"doctype": name}
            )
        app = dt.app or scaffold.owning_app(dt)
        target = dt = dt.model_copy(update={"app": app})
    else:
        chosen = (await local_changes(session, name)).by_default if paths is None else paths
        if not chosen:
            raise unprocessable(_("Choose the changes to write"))
        if _MODULE in chosen:
            raise unprocessable(
                _("Move the DocType's folder to another module by hand: it holds code")
            )
        try:
            target = DocType.model_validate(pick(base.definition, current, chosen))
        except ValueError as e:
            raise unprocessable(
                _("These changes cannot be written on their own: %(error)s") % {"error": e}
            ) from e
    doctype_registry.validate(target)

    path, written = _write_files(target)
    conflicts = base.conflicts if base else []
    merged, new_base = take_source(
        dt,
        Base(target.model_dump(mode="json"), conflicts, base.unsure if base else []),
        written,
        check=doctype_registry.validate,
    )
    if merged.model_dump(mode="json") != current:
        await doctype_registry.update(merged, session, require_engine(), sync=True)
    await store.set_base(session, name, new_base)
    log.info("doctype.written_to_app", doctype=name, app=dt.app, path=path)
    return path


def _files_moved(dt: DocType, base: Base | None) -> bool:
    """The files are not what the last sync read (*base*)."""
    source = _in_files(dt, base)
    if base is None or source is None:
        return (base is None) != (source is None)
    return bool(diff(base.definition, source.model_dump(mode="json")))


def _write_files(dt: DocType) -> tuple[str, DocType]:
    """Write *dt* into the files of its apps, all or none; the path of its JSON
    and the DocType read back - what the next ``grunt migrate`` compares with."""
    try:
        with restored_on_error(scaffold.doctype_files(dt)):
            path = scaffold.export_doctype_files(dt, app_name=dt.app or None)
            if path is None:
                raise unprocessable(
                    _("No installed app has the module “%(module)s”") % {"module": dt.module}
                )
            written = read_source(Path(path), dt.app or "")
            if lost := {f.fieldname for f in dt.fields} - {f.fieldname for f in written.fields}:
                raise unprocessable(
                    _("The files would not hold the fields: %(fields)s")
                    % {"fields": ", ".join(sorted(lost))}
                )
    except OSError as e:
        raise unprocessable(
            _("Cannot write to %(path)s: %(error)s")
            % {"path": e.filename or dt.app, "error": e.strerror or e}
        ) from e
    return path, written


def _check_apps(dt: DocType) -> None:
    """Every part belongs to an app of this site: written to another's files it
    would be read by nobody here - and gone from the site."""
    others = {f.source_app for f in dt.fields if f.source_app}
    others |= {app for f in dt.fields for app in f.ext_base or {}}
    others -= {dt.app}
    if not others:
        return
    if unknown := others - set(site_manager.get_installed_apps(site_cache_key())) | (
        others & {"grunt"}
    ):
        raise unprocessable(
            _("Fields belong to apps that are not on this site: %(apps)s")
            % {"apps": ", ".join(sorted(unknown))}
        )


def _check_file_names(dt: DocType) -> None:
    """The names become folders and Python code - on a production site too."""
    for name in (dt.name, dt.module, dt.app):
        if name and (not _FILE_NAME.fullmatch(name) or keyword.iskeyword(name)):
            raise unprocessable(
                _("“%(name)s” cannot name a file: use Latin letters, digits and _") % {"name": name}
            )


async def discard(session: AsyncSession, name: str) -> None:
    """Put back what the files gave at the last sync. Saved like any edit of the
    DocType (its write permission, the Permission Log); columns with data stay."""
    dt = await _stored(session, name)
    base = await _base(session, dt)
    if base is None:
        raise unprocessable(
            _("DocType “%(doctype)s” is not in any app's files") % {"doctype": name}
        )
    skip = {"name", "permissions_base", "permissions_outdated"}
    values = {k: v for k, v in base.definition.items() if k not in skip}
    await documents.save_doc("DocType", name, values)
    await store.set_base(session, name, Base(base.definition, []))
