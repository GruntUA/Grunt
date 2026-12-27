"""Writing source files so that a failure leaves the old ones."""

import os
import shutil
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Replace *path* with *text* at once - never a half-written file."""
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def restored_on_error(paths: Iterable[Path]) -> Iterator[None]:
    """Put *paths* back as they were when the block raises: old contents, no new
    files, no new folders."""
    before = {p: p.read_text(encoding="utf-8") if p.exists() else None for p in paths}
    folders = {d for p in before for d in p.parents if not d.exists()}
    try:
        yield
    except BaseException:
        for path, text in before.items():
            if text is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or path.read_text(encoding="utf-8") != text:
                write_atomic(path, text)
        for folder in sorted(folders, reverse=True):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        raise
