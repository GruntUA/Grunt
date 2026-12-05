"""Validation and type coercion for Documents."""

import re
from datetime import date, datetime
from typing import Any

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.document.validators import validate_field_value
from grunt.i18n import _
from grunt.i18n.meta import option_values
from grunt.log import log
from grunt.metadata.field import get_field_type_class, is_physical_fieldtype
from grunt.utils.dates import relative_date, site_timezone
lazy from grunt.document.meta import Meta
lazy from grunt.errors import forbidden
lazy from grunt.metadata.doctype import DocType
lazy from grunt.metadata.dynamic_options import resolve_field_options
lazy from grunt.metadata.registry import doctype_registry

# "file" fields (Attach / Image) hold a stored file (a site-relative URL) or a
# link to a file elsewhere, kept as is without downloading it. Nothing else - a
# stored ``javascript:`` value would become a clickable link in the form.
_FILE_URL = re.compile(r"^(?:/(?!/)|https?://[^\s/]+)", re.IGNORECASE)


def _label(field: Any) -> dict[str, str]:
    """``{"label": <translated field label>}`` for message interpolation."""
    return {"label": _(field.label or field.fieldname)}


def _select_error(field: Any, data: dict[str, Any], existing: dict[str, Any] | None) -> str | None:
    """A Select value that is not one of the field's options. A field without
    options (filled at runtime) takes any value, and a stored value the update
    leaves as it is stays - an option removed later must not lock old documents.
    An option written in another case (``put`` for ``PUT``) is stored as the option."""
    value = data.get(field.fieldname)
    if field.fieldtype != "Select" or value is None or value == "":
        return None
    if existing is not None and existing.get(field.fieldname) == value:
        return None
    options = option_values(resolve_field_options(field))
    if not options or str(value) in options:
        return None
    folded = str(value).casefold()
    for option in options:
        if option.casefold() == folded:
            data[field.fieldname] = option
            return None
    return f"{field.fieldname}: " + _("“%(value)s” is not one of the options of “%(field)s”") % {
        "value": value,
        "field": _label(field)["label"],
    }


def _validate_data(
    doctype: DocType,
    data: dict[str, Any],
    partial: bool = False,
    ignore_required: bool = False,
) -> list[str]:
    """Validate document data against DocType fields."""
    errors: list[str] = []
    for field in doctype.fields:
        if not is_physical_fieldtype(field.fieldtype):
            continue

        value = data.get(field.fieldname)

        if field.required and not ignore_required:
            if partial and field.fieldname not in data:
                continue
            if (value is None or value == "") and field.default is None:
                errors.append(
                    f"{field.fieldname}: " + _("Field “%(label)s” is required") % _label(field)
                )

        if (
            field.has_trait("file")
            and isinstance(value, str)
            and value
            and not _FILE_URL.match(value)
        ):
            errors.append(
                f"{field.fieldname}: "
                + _("Field “%(label)s” must be a file or an http(s) link") % _label(field)
            )

        if field.validator and value is not None and value != "":
            error = validate_field_value(
                field.validator, str(value), field.label or field.fieldname
            )
            if error:
                errors.append(f"{field.fieldname}: {error}")

        if value is not None and value != "":
            errors.extend(f"{field.fieldname}: {e}" for e in _rule_errors(field, value))

    return errors


def _rule_errors(field: Any, value: Any) -> list[str]:
    """What the field's rules say about a filled-in *value*: length, numeric
    and date range, format. The field's ``validation_message``, when set,
    stands in for each of these messages."""
    found: list[str] = []
    text = str(value)
    column_spec = get_field_type_class(field.fieldtype).column_for(field)
    if column_spec is not None:
        sa_type_name, *args = column_spec
        # SQLite doesn't enforce VARCHAR length - check it ourselves so a
        # value that "fits" in dev doesn't fail only once deployed on
        # Postgres/MySQL, where VARCHAR(n) is a hard limit.
        if sa_type_name == "String" and args and len(text) > args[0]:
            found.append(
                _("Field “%(label)s” is too long (maximum %(max)s characters)")
                % {**_label(field), "max": args[0]}
            )
    if field.min_length and isinstance(value, str) and len(value) < field.min_length:
        found.append(
            _("Field “%(label)s” is too short (minimum %(min)s characters)")
            % {**_label(field), "min": field.min_length}
        )

    if field.min_value is not None or field.max_value is not None:
        number = field.coerce(value)
        if isinstance(number, int | float) and not isinstance(number, bool):
            if field.min_value is not None and number < field.min_value:
                found.append(
                    _("Field “%(label)s” must be at least %(min)s")
                    % {**_label(field), "min": field.min_value}
                )
            if field.max_value is not None and number > field.max_value:
                found.append(
                    _("Field “%(label)s” must be at most %(max)s")
                    % {**_label(field), "max": field.max_value}
                )

    if field.min_date or field.max_date:
        found.extend(_date_range_errors(field, value))

    if field.regex:
        try:
            matched = re.match(field.regex, text)
        except re.error:
            log.warning("field.invalid_regex", fieldname=field.fieldname, pattern=field.regex)
        else:
            if not matched:
                found.append(_("Field “%(label)s” does not match the format") % _label(field))

    if found and field.validation_message:
        return [_(field.validation_message)]
    return found


def _bound_date(bound: str | None) -> date | None:
    """A ``min_date`` / ``max_date``: an ISO date or ``today`` / ``today±N``."""
    if not bound:
        return None
    resolved = relative_date(bound)
    if resolved is not None:
        return resolved
    try:
        return date.fromisoformat(bound.strip()[:10])
    except ValueError:
        log.warning("field.invalid_date_bound", bound=bound)
        return None


def _date_range_errors(field: Any, value: Any) -> list[str]:
    day = field.coerce(value)
    if isinstance(day, datetime):
        day = day.astimezone(site_timezone()).date() if day.tzinfo else day.date()
    if not isinstance(day, date):
        return []
    found: list[str] = []
    low, high = _bound_date(field.min_date), _bound_date(field.max_date)
    if low is not None and day < low:
        found.append(
            _("Field “%(label)s” must be on or after %(min)s")
            % {**_label(field), "min": low.strftime("%d.%m.%Y")}
        )
    if high is not None and day > high:
        found.append(
            _("Field “%(label)s” must be on or before %(max)s")
            % {**_label(field), "max": high.strftime("%d.%m.%Y")}
        )
    return found


async def validate_child_rows(
    doctype: DocType, data: dict[str, Any], ignore_required: bool = False
) -> list[str]:
    """Validate the rows of every child table present in *data* against the
    child DocType - each error is reported on the table field with its row
    number (``items: Row 2: Field “Qty” is required``)."""

    errors: list[str] = []
    for field in Meta(doctype).get_child_table_fields():
        rows = data.get(field.fieldname)
        if not isinstance(rows, list) or not rows:
            continue
        child_dt = await doctype_registry.get(field.options)
        for idx, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            # A structural row (Tab / Section / Column in a DocField table) holds no data.
            if get_field_type_class(row.get("fieldtype", "")).is_layout:
                continue
            for error in _validate_data(child_dt, row, ignore_required=ignore_required):
                message = error.split(": ", 1)[-1]
                errors.append(
                    f"{field.fieldname}: "
                    + _("Row %(idx)s: %(error)s") % {"idx": idx, "error": message}
                )
    return errors


def refuse_set_once_changes(
    dt: Any, data: dict[str, Any], existing: dict[str, Any], user: str | None
) -> None:
    """403 when *data* changes a ``set_only_once`` field that already holds a
    value. The internal system user (imports, fixtures, migrations) may."""
    if user == SYSTEM_USER_ID:
        return
    locked = [
        f.fieldname
        for f in dt.fields
        if f.set_only_once
        and f.fieldname in data
        and existing.get(f.fieldname) not in (None, "")
        and data[f.fieldname] != existing.get(f.fieldname)
    ]
    if locked:
        raise forbidden(
            _("“%(fields)s” can't be changed once set")
            % {"fields": ", ".join(dt.get_label(f) for f in locked)}
        )


async def validate_select_values(
    doctype: DocType, row: dict[str, Any], existing: dict[str, Any] | None = None
) -> list[str]:
    """Select values of the row about to be stored - its child rows too - that
    are not one of their options (:func:`_select_error`). Run after the save
    hooks, so a value a controller or a server script set is checked as well;
    *existing* - the stored document an update changes (a child row is matched
    by ``name``)."""
    errors = [e for f in doctype.fields if (e := _select_error(f, row, existing))]
    for field in Meta(doctype).get_child_table_fields():
        rows = row.get(field.fieldname)
        if not isinstance(rows, list) or not rows:
            continue
        child_dt = await doctype_registry.get(field.options)
        stored = {
            r.get("name"): r
            for r in (existing or {}).get(field.fieldname) or []
            if isinstance(r, dict) and r.get("name")
        }
        for idx, child in enumerate(rows, start=1):
            if not isinstance(child, dict):
                continue
            # A structural row (Tab / Section / Column in a DocField table) holds no data.
            if get_field_type_class(child.get("fieldtype", "")).is_layout:
                continue
            before = stored.get(child.get("name")) if child.get("name") else None
            for f in child_dt.fields:
                if error := _select_error(f, child, before):
                    errors.append(
                        f"{field.fieldname}: "
                        + _("Row %(idx)s: %(error)s")
                        % {"idx": idx, "error": error.split(": ", 1)[-1]}
                    )
    return errors
