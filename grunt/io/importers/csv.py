"""CSV importer."""

import csv
import io
from pathlib import Path
from typing import Any, ClassVar

from grunt.io.importers.registry import Importer

#: Tried in order: UTF-8 (with or without BOM), then the Windows Cyrillic code
#: page Excel uses for "CSV" in Ukrainian/Russian Windows.
ENCODINGS = ("utf-8-sig", "cp1251")
DELIMITERS = ",;\t|"
_SNIFF_BYTES = 64 * 1024


def decode(raw: bytes) -> str:
    for encoding in ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def sniff_delimiter(text: str) -> str:
    """The delimiter of *text*: ``csv.Sniffer`` on its start, a comma if unsure."""
    sample = text[:_SNIFF_BYTES]
    try:
        return csv.Sniffer().sniff(sample, delimiters=DELIMITERS).delimiter
    except csv.Error:
        first = sample.split("\n", 1)[0]
        counts = {d: first.count(d) for d in DELIMITERS}
        best = max(counts, key=lambda d: counts[d])
        return best if counts[best] else ","


class CsvImporter(Importer):
    id = "csv"
    label = "CSV"
    accepted_extensions = ["csv", "txt"]
    options: ClassVar[frozenset[str]] = frozenset({"delimiter"})

    def read(
        self,
        file_path: Path,
        limit: int | None = None,
        *,
        delimiter: str | None = None,
        **_options: Any,
    ) -> list[list[Any]]:
        """*delimiter* - one character; None sniffs it from the file."""
        text = decode(file_path.read_bytes())
        reader = csv.reader(
            io.StringIO(text, newline=""), delimiter=delimiter or sniff_delimiter(text)
        )
        rows: list[list[Any]] = []
        for i, row in enumerate(reader):
            if limit is not None and i >= limit:
                break
            rows.append(row)
        return rows
