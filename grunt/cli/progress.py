"""Terminal progress for long CLI commands (backups, cloud transfers).

The work reports into a :class:`grunt.progress.Progress` - the same object the
background jobs panel follows - and :func:`cli_progress` mirrors it on stderr,
so stdout keeps only the command's result:

* in a terminal - a rich bar with the stage, «step N/M», bytes, speed and ETA;
  a part of unknown size (a ``pg_dump``) pulses instead;
* without one (logs, CI) - one line per stage; set a ``stage`` to get one.
"""

import asyncio
import io
import sys
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import IO, Any

lazy from rich.console import Console
lazy from rich.progress import (
    BarColumn,
    DownloadColumn,
    MofNCompleteColumn,
    TaskProgressColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
lazy from rich.progress import Progress as Bar

from grunt.progress import Progress, Unit
from grunt.utils.aio import cancel_and_wait

REFRESH_SECONDS = 0.2


def _label(p: Progress) -> str:
    stage = p.stage or p.title
    return f"{stage} ({p.step}/{p.steps})" if p.steps > 1 and p.step else stage


async def _watch(p: Progress, show: Callable[[Progress], None]) -> None:
    """Call *show* every :data:`REFRESH_SECONDS` while the work runs, and once at the end."""
    try:
        while True:
            show(p)
            await asyncio.sleep(REFRESH_SECONDS)
    finally:
        show(p)


class _StageLines(Progress):
    """Prints a line whenever the stage changes - from :meth:`set` itself, so a
    stage shorter than a refresh is not lost; safe from the worker thread."""

    def __init__(self, title: str, stream: IO[str], unit: Unit):
        super().__init__(title, user=None, unit=unit)
        self._stream = stream
        self._last: str | None = None

    def set(self, **changes: Any) -> None:
        super().set(**changes)
        if changes.get("stage") and self.stage != self._last:
            self._last = self.stage
            print(_label(self), file=self._stream, flush=True)


@asynccontextmanager
async def cli_progress(
    title: str, *, unit: Unit = "bytes", stream: IO[str] | None = None
) -> AsyncGenerator[Progress]:
    """A :class:`Progress` for the enclosed work, shown on *stream* (stderr) as it goes.

    *unit* - ``"bytes"`` (sizes and speed) or ``None`` (a count: «12/340»).
    """
    out = stream or sys.stderr or io.StringIO()  # no stderr at all: pythonw
    if not out.isatty():
        yield _StageLines(title, out, unit)
        return

    p = Progress(title, user=None, unit=unit)
    amount = (
        [DownloadColumn(), TransferSpeedColumn()] if unit == "bytes" else [MofNCompleteColumn()]
    )
    bar = Bar(
        TextColumn("{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        *amount,
        TimeRemainingColumn(),
        console=Console(file=out),
        transient=True,
    )
    task = bar.add_task(title, total=None)

    def show(p: Progress) -> None:
        # Unknown total (pg_dump): rich pulses the bar while total is None.
        total = p.total or None
        done = min(p.done, total) if total else p.done
        bar.update(task, description=_label(p), total=total, completed=done)

    with bar:
        watcher = asyncio.create_task(_watch(p, show))
        try:
            yield p
        finally:
            await cancel_and_wait(watcher)
