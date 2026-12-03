"""Database dump archives - what the dialects write and :mod:`grunt.backups` keeps.

A leaf: the dialects dump and restore (``Dialect.dump`` / ``restore``), the
backups package orchestrates them - both take the compression settings and the
error from here, so a dialect never imports the backups package.
"""

import os
from compression import zstd
from typing import Any

# zstd 9: ~40% smaller than gzip 6 and faster; 19 squeezes more at ~25× the time.
DEFAULT_COMPRESSION_LEVEL = 9
MAX_COMPRESSION_LEVEL = 19


class BackupError(RuntimeError):
    pass


def zstd_options(level: int) -> dict:
    """Compression *level* (clamped) on half the cores - the site keeps serving meanwhile."""
    options = {
        zstd.CompressionParameter.compression_level: min(max(level, 1), MAX_COMPRESSION_LEVEL)
    }
    workers = max((os.cpu_count() or 1) // 2, 1)
    if workers > 1 and zstd.CompressionParameter.nb_workers.bounds()[1] > 0:
        options[zstd.CompressionParameter.nb_workers] = workers
    return options


class CountingReader:
    """A file whose reads advance *progress* (a ``grunt.progress.Progress``) -
    a big file moves the bar as it is read."""

    def __init__(self, f: Any, progress: Any):
        self._f = f
        self._progress = progress

    def read(self, size: int = -1, /) -> bytes:
        chunk = self._f.read(size)
        self._progress.advance(len(chunk))
        return chunk

    def write(self, b: bytes, /) -> int:
        raise OSError("CountingReader is read-only")

    def tell(self) -> int:
        return self._f.tell()

    def seekable(self) -> bool:
        return False  # a seek would skew the count

    def seek(self, pos: int, /) -> int:
        raise OSError("CountingReader is not seekable")

    def close(self) -> None:
        self._f.close()


class NoProgress:
    """Stands in for a ``Progress`` nobody follows."""

    def set(self, **_changes: Any) -> None:
        pass

    def advance(self, _n: int) -> None:
        pass
