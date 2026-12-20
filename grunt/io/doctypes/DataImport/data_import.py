import io
import json
import re
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from grunt.data_import.values import CellError, ValueResolver, unresolved_values
from grunt.document.base import Document
from grunt.i18n import _
from grunt.io.exporters.registry import get_exporter
from grunt.io.exporters.sanitize import escape_formula
from grunt.io.importers.registry import get_importer_for_file
from grunt.local import muted_notifications
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.permissions.guards import doctype_guard
lazy from grunt.db.api import GruntDB
lazy from grunt.document.api import documents
lazy from grunt.errors import not_found, throw
lazy from grunt.storage.cloud.files import blob_path
lazy from grunt.storage.doctypes.File.file import File
lazy from grunt.storage.files import CONTENT_URL
lazy from grunt.storage.remote import RemoteFileError, fetch_file

#: Rows imported between two commits of the progress (and of the rows themselves):
#: a worker that dies loses at most this many, and the retry resumes after them.
CHECKPOINT_ROWS = 20

DELIMITERS = {"Comma": ",", "Semicolon": ";", "Tab": "\t", "Pipe": "|"}

_SHEET = re.compile(r"^https://docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]+)")
_GID = re.compile(r"gid=(\d+)")


def google_sheet_csv_url(url: str) -> str:
    """The CSV export link of a Google Sheets *url* (the tab in ``gid``, if any)."""
    m = _SHEET.match(url.strip())
    if not m:
        throw(_("Not a Google Sheets link: %(url)s") % {"url": url}, "VALIDATION")
    gid = _GID.search(url)
    export = f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv"
    return f"{export}&gid={gid.group(1)}" if gid else export


def _cell(value: Any) -> Any:
    """A cell as stored in the error log (JSON)."""
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _safe_cell(value: Any) -> Any:
    """A cell for an XLSX the user opens - text that would run as a formula escaped."""
    return escape_formula(value) if isinstance(value, str) else value


def _blank(row: list[Any]) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in row)


def _message(exc: BaseException) -> str:
    """What an exception says to the user - not its ``repr``."""
    for attr in ("message", "detail"):
        value = getattr(exc, attr, None)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict) and isinstance(value.get("message"), str):
            return value["message"]
    return str(exc) or type(exc).__name__


class DataImport(Document):
    """DocType controller for DataImport."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    doctype_name: str  # Document type
    google_sheets_url: str | None = None  # Google Sheets link
    file: str | None = None  # File (CSV / XLSX)
    delimiter: str | None = None  # CSV delimiter
    import_type: str | None = None  # Import type
    update_key: str | None = None  # Update key
    mapping: dict[str, str] | None = None  # Column mapping
    value_mapping: dict[str, dict[str, Any]] | None = None  # Value mapping
    dry_run: bool | None = None  # Validate only (no writes)
    skip_required_validation: bool | None = None  # Skip required fields
    mute_notifications: bool | None = None  # Don't send notifications
    status: str | None = None  # Status
    total_rows: int | None = None  # Total rows
    processed_rows: int | None = None  # Processed
    error_count: int | None = None  # Errors
    error_log: Any | None = None  # Error log
    next_row: int | None = None  # Next row

    # end: auto-generated types

    async def validate(self) -> None:
        # The import runs as SYSTEM_USER: whoever sets it up needs `import`.
        await doctype_guard(self.doctype_name, "import")
        if self.google_sheets_url and not self.file:
            await self.fetch_google_sheet()
        if not self.file:
            throw(_("Attach a file or give a Google Sheets link"), "VALIDATION")

    # File

    async def fetch_google_sheet(self) -> None:
        """Download the sheet in ``google_sheets_url`` as CSV into ``file``.

        Only a sheet shared as «Anyone with the link» can be read - for any
        other Google answers with its sign-in page, not a CSV.
        """
        url = google_sheet_csv_url(str(self.google_sheets_url))
        try:
            row = await fetch_file(
                url,
                attached_to_doctype="DataImport" if self.name else None,
                attached_to_id=str(self.name) if self.name else None,
            )
        except RemoteFileError as exc:
            throw(_("Could not download the sheet: %(error)s") % {"error": exc}, "VALIDATION")
        if not str(row.get("file_name") or "").lower().endswith(".csv"):
            # The refused save rolls the File back with it.
            throw(
                _("Google returned no table - share the sheet as “Anyone with the link”"),
                "VALIDATION",
            )
        self.file = CONTENT_URL.format(row["name"])

    async def _resolve_file_path(self) -> tuple[Path, str]:
        """Resolve the attached file reference to its blob's path and file name.

        Only resolves through a real `File` document + the storage
        backend - `self.file` is a plain string field an authenticated
        user (anyone with create rights on DataImport) fully controls.
        Treating it as a raw filesystem path (as this used to, via
        `Path(self.file).exists()`) is a path-traversal / arbitrary local
        file read: `{"file": "/etc/passwd"}` (or any other server-local
        path readable by the app process) would be "imported" and its
        contents surfaced back through get_import_preview()'s headers/rows.
        """
        file_id = parse_qs(urlparse(self.file or "").query).get("file_id", [None])[0]
        if file_id:
            doc = await File.find_doc(file_id)
            if doc and doc.content_hash:
                path = await blob_path(doc.content_hash)
                if path.exists():
                    # Blobs carry no extension - the importer goes by the name.
                    return path, doc.file_name

        raise FileNotFoundError(f"Import file not found: {self.file}")

    def _read_file(
        self, file_path: Path, file_name: str, limit: int | None = None
    ) -> list[list[Any]]:
        """Read CSV or XLSX file via the io importer registry."""
        imp = get_importer_for_file(file_name)
        if imp is None:
            raise ValueError(
                _("Unsupported file format: %(format)s") % {"format": Path(file_name).suffix}
            )
        options: dict[str, Any] = {"delimiter": DELIMITERS.get(str(self.delimiter or ""))}
        return imp.read(
            file_path, limit=limit, **{k: v for k, v in options.items() if k in imp.options}
        )

    async def _table(self, limit: int | None = None) -> tuple[list[str], list[list[Any]]]:
        """``(headers, rows)`` of the file."""
        file_path, file_name = await self._resolve_file_path()
        data = self._read_file(file_path, file_name, limit=limit)
        headers = [str(h).strip() if h is not None else "" for h in (data[0] if data else [])]
        return headers, data[1:]

    async def _meta(self) -> Any:
        dt = await self.grunt.get_meta(self.doctype_name)
        if dt is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": self.doctype_name})
        return dt

    def _mapping(self) -> dict[str, str]:
        mapping = self.mapping or {}
        return mapping if isinstance(mapping, dict) else {}

    def _value_mapping(self) -> dict[str, dict[str, Any]]:
        value_mapping = self.value_mapping or {}
        return value_mapping if isinstance(value_mapping, dict) else {}

    # Preview

    async def get_import_preview(self) -> dict[str, Any]:
        """Extract headers and first 5 data rows for column mapping."""
        headers, rows = await self._table(limit=6)  # header + 5 rows
        dt = await self._meta()

        suggestions: dict[str, str] = {}
        for header in headers:
            for field in dt.fields:
                if (
                    field.label.lower() == header.lower()
                    or field.fieldname.lower() == header.lower()
                ):
                    suggestions[header] = field.fieldname
                    break

        return {
            "headers": headers,
            "preview_rows": rows,
            "suggested_mapping": suggestions,
            "doctype_fields": [
                {
                    "fieldname": f.fieldname,
                    "label": f.label,
                    "fieldtype": f.fieldtype,
                    "required": f.required,
                }
                for f in dt.get_physical_fields()
            ],
        }

    async def check_values(self, mapping: dict[str, str] | None = None) -> dict[str, Any]:
        """What the import would stumble on, before it runs: the cells of each
        mapped column that can't be converted (to map them in ``value_mapping``)
        and warnings about the mapping itself.

        *mapping* - the column mapping being edited (default: the saved one).
        """
        mapping = {k: v for k, v in (mapping or self._mapping()).items() if v}
        headers, rows = await self._table()
        dt = await self._meta()
        index = {h: i for i, h in enumerate(headers)}
        columns = {
            field: [row[index[col]] if index[col] < len(row) else None for row in rows]
            for col, field in mapping.items()
            if col in index and dt.get_field(field) is not None
        }
        # Without value_mapping: the UI lists every cell needing an answer,
        # the answered ones too.
        unresolved = await unresolved_values(ValueResolver(dt), columns)

        warnings: list[str] = []
        sources: dict[str, list[str]] = {}
        for col, field in mapping.items():
            sources.setdefault(field, []).append(col)
        for field, cols in sources.items():
            if len(cols) > 1:
                warnings.append(
                    _("Several columns go to “%(field)s”: %(columns)s - the last one wins")
                    % {"field": self._label(dt, field), "columns": ", ".join(cols)}
                )
        if self.import_type == "Update Existing":
            if not self.update_key:
                warnings.append(_("The update key is not specified"))
            elif self.update_key not in sources:
                warnings.append(
                    _("No column is mapped to the update key “%(field)s”")
                    % {"field": self._label(dt, self.update_key)}
                )
        elif not self.skip_required_validation:
            missing = [
                self._label(dt, f.fieldname)
                for f in dt.get_required_fields()
                if f.fieldname not in sources and f.default is None
            ]
            if missing:
                warnings.append(
                    _("Required fields not mapped: %(fields)s") % {"fields": ", ".join(missing)}
                )
        unmapped = [h for h in headers if h and h not in mapping]
        if unmapped:
            warnings.append(
                _("Columns that will not be imported: %(columns)s")
                % {"columns": ", ".join(unmapped)}
            )

        return {
            "unresolved": unresolved,
            "fields": {fieldname: self._field_info(dt, fieldname) for fieldname in unresolved},
            "warnings": warnings,
        }

    @staticmethod
    def _label(dt: Any, fieldname: str) -> str:
        field = dt.get_field(fieldname)
        return (field.label if field else None) or fieldname

    @staticmethod
    def _field_info(dt: Any, fieldname: str) -> dict[str, Any]:
        field = dt.get_field(fieldname)
        return {
            "fieldname": fieldname,
            "label": field.label if field else fieldname,
            "fieldtype": field.fieldtype if field else "Data",
            "options": field.options if field else None,
        }

    # Run

    async def run(self) -> None:
        """Execute the import process (or dry-run validation).

        Progress, the rows written so far and the error log are committed
        together every :data:`CHECKPOINT_ROWS` rows. A run that finds the
        import ``In Progress`` (the worker died, the task is retried) resumes
        after the last checkpoint instead of importing those rows again.
        """
        resume = self.status == "In Progress" and (self.next_row or 0) > 0
        start = int(self.next_row or 0) if resume else 0
        errors: list[dict[str, Any]] = list(self._errors()) if resume else []
        processed = int(self.processed_rows or 0) if resume else 0
        await self._save_state(
            status="In Progress",
            next_row=start,
            processed_rows=processed,
            error_count=len(errors),
            error_log=errors,
        )

        try:
            headers, all_rows = await self._table()
            dt = await self._meta()
        except Exception as exc:
            await self._fail(_message(exc))
            return
        # Blank rows (Excel's trailing ones, separators) are not data.
        rows = [(i + 2, row) for i, row in enumerate(all_rows) if not _blank(row)]
        if not rows and not headers:
            await self._fail(_("File is empty"))
            return
        total = len(rows)
        await self._save_state(total_rows=total)

        resolver = ValueResolver(dt, self._value_mapping())
        mapping = self._mapping()
        # What the write requires: a required field without a default.
        required_fields = {f.fieldname for f in dt.get_required_fields() if f.default is None}
        session = self.session

        with muted_notifications(bool(self.mute_notifications)):
            for idx in range(start, total):
                row_num, row = rows[idx]
                try:
                    data = await self._row_data(headers, row, mapping, resolver)
                    if self.dry_run:
                        await self._check_row(data, required_fields)
                    else:
                        async with session.begin_nested():
                            await self._write_row(data)
                    processed += 1
                except Exception as exc:
                    errors.append(
                        {"row": row_num, "error": _message(exc), "values": [_cell(v) for v in row]}
                    )
                done = idx + 1
                if done % CHECKPOINT_ROWS == 0 or done == total:
                    await self._save_state(
                        next_row=done,
                        processed_rows=processed,
                        error_count=len(errors),
                        error_log=errors,
                    )
                    await self.publish_progress(processed, total, commit=False)

        status = "Success" if not errors else ("Partial Success" if processed > 0 else "Failed")
        await self._save_state(
            status=status,
            total_rows=total,
            processed_rows=processed,
            error_count=len(errors),
            error_log=errors,
        )
        await self._announce()

    async def _row_data(
        self,
        headers: list[str],
        row: list[Any],
        mapping: dict[str, str],
        resolver: ValueResolver,
    ) -> dict[str, Any]:
        cells = dict(zip(headers, row, strict=False))
        data: dict[str, Any] = {}
        for col, fieldname in mapping.items():
            if fieldname and col in cells:
                data[fieldname] = await resolver.convert(fieldname, cells[col])
        return data

    async def _check_row(self, data: dict[str, Any], required_fields: set[str]) -> None:
        """Dry run: what the write would refuse without writing."""
        if not self.skip_required_validation and self.import_type != "Update Existing":
            # A field no column maps is missing in every row, as in the write (#383).
            missing = [f for f in required_fields if data.get(f) in (None, "")]
            if missing:
                raise CellError(
                    _("Required fields are missing or empty: %(fields)s")
                    % {"fields": ", ".join(sorted(missing))}
                )
        if self.import_type == "Update Existing":
            await self._existing(data)

    async def _existing(self, data: dict[str, Any]) -> str:
        """The document an Update Existing row updates."""
        key = self.update_key
        if not key:
            raise CellError(_("The update key is not specified"))
        key_value = data.get(key)
        if key_value in (None, ""):
            raise CellError(_("The key value “%(key)s” is missing in the row") % {"key": key})
        found = await self.grunt.get_list(
            self.doctype_name, filters={key: key_value}, fields=["name"], limit=1
        )
        if not found:
            raise CellError(
                _("Document with %(key)s=%(value)s not found") % {"key": key, "value": key_value}
            )
        return str(found[0]["name"])

    async def _write_row(self, data: dict[str, Any]) -> None:
        skip_required = bool(self.skip_required_validation)
        if self.import_type == "Update Existing":
            name = await self._existing(data)
            await self.grunt.save_doc(self.doctype_name, name, data, ignore_required=skip_required)
        else:
            await self.grunt.new_doc(self.doctype_name, data, ignore_required=skip_required)

    def _errors(self) -> list[dict[str, Any]]:
        raw = self.error_log
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                return []
        return [e for e in raw or [] if isinstance(e, dict)]

    async def _save_state(self, **values: Any) -> None:
        """Write *values* into this DataImport row and commit - the import's
        state lives outside the document pipeline (no version per checkpoint)."""
        for key, value in values.items():
            self.data[key] = value
        await GruntDB().set_value("DataImport", str(self.name), values)
        await self.session.commit()

    async def _fail(self, message: str) -> None:
        await self._save_state(
            status="Failed", error_log=[{"row": 0, "error": message}], error_count=1
        )
        await self._announce()

    async def _announce(self) -> None:
        try:
            from grunt.api.v1.ws import manager

            await manager.broadcast_doc(
                "DataImport",
                str(self.name),
                "doc_change",
                {
                    "source": "import",
                    "status": self.status,
                    "processed_rows": self.processed_rows,
                    "total_rows": self.total_rows,
                    "error_count": self.error_count,
                    "error_log": self.error_log,
                },
            )
        except Exception:
            log.exception("suppressed_error")

    # Failed rows

    async def failed_rows_xlsx(self) -> tuple[bytes, str]:
        """The rows the import skipped, as an XLSX with the file's own headers
        and an extra error column - fix them and import that file again."""
        import openpyxl

        headers, _rows = await self._table(limit=1)
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.append([_safe_cell(h) for h in [*headers, _("Import error")]])
        for entry in self._errors():
            values = list(entry.get("values") or [])
            values += [None] * (len(headers) - len(values))
            # Cells come from an untrusted file (the error text quotes them):
            # `=HYPERLINK(...)` must stay text, not a live formula (CWE-1236).
            ws.append([_safe_cell(v) for v in [*values[: len(headers)], entry.get("error")]])
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue(), f"{str(self.doctype_name).lower()}_failed_rows.xlsx"

    # Export helpers (called from API endpoints)

    @classmethod
    async def export_doctype(
        cls,
        doctype: str,
        *,
        filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        fmt: str = "csv",
        limit: int = 10_000,
    ) -> tuple[bytes, str]:
        """Export documents of *doctype* via the io exporter registry.

        Returns ``(file_bytes, filename)``.
        """
        exporter = get_exporter(fmt)
        if exporter is None:
            raise ValueError(_("Unknown export format: %(format)s") % {"format": fmt})

        dt = await doctype_registry.get_meta(doctype)
        if dt is None:
            raise ValueError(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
        exportable = [f for f in dt.get_physical_fields() if not f.is_secret]
        if fields:
            exportable = [f for f in exportable if f.fieldname in fields]

        rows = await documents.get_list(
            doctype,
            filters=filters,
            fields=[f.fieldname for f in exportable],
            limit=limit,
        )

        content = await exporter.export(doctype, rows, exportable)
        return content, exporter.filename(doctype)

    @classmethod
    async def download_template(
        cls,
        doctype: str,
        *,
        fmt: str = "csv",
    ) -> tuple[bytes, str]:
        """Return an empty import template (headers only) for *doctype*."""
        exporter = get_exporter(fmt)
        if exporter is None:
            raise ValueError(_("Unknown format: %(format)s") % {"format": fmt})

        dt = await doctype_registry.get_meta(doctype)
        if dt is None:
            raise ValueError(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
        exportable = dt.get_physical_fields()
        content = await exporter.export(doctype, [], exportable)
        filename = f"{doctype.lower()}_template.{exporter.file_extension}"
        return content, filename
