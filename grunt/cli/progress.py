"""Terminal progress for long CLI commands (backups, cloud transfers).

The work reports into a :class:`grunt.progress.Progress` - the same object the
background jobs panel follows - and :func:`cli_progress` mirrors it on stderr,
so stdout keeps only the command's result:

* in a terminal - a rich bar with the stage, «step N/M», bytes, speed and ETA;
  a part of unknown size (a ``pg_dump``) pulses instead;
* without one (logs, CI, ``grunt update``, which shows the last line next to its
  spinner) - one line per stage; set a ``stage`` to get one. A long stage of a
  known size repeats its line with the percentage: «Archiving files (2/2) 45%».
"""

import asyncio
import io
import sys
import time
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
PERCENT_LINE_SECONDS = 5  # without a terminal: at most one percentage line in so long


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
    stage shorter than a refresh is not lost; safe from the worker thread.
    Between them, the percentage of the whole work every few seconds."""

    def __init__(self, title: str, stream: IO[str], unit: Unit):
        super().__init__(title, user=None, unit=unit)
        self._stream = stream
        self._last: str | None = None
        self._percent = 0
        self._printed_at = time.monotonic()

    def set(self, **changes: Any) -> None:
        super().set(**changes)
        if changes.get("stage") and self.stage != self._last:
            self._last = self.stage
            self._print(_label(self))
        else:
            self._show_percent()

    def advance(self, n: int) -> None:
        super().advance(n)
        self._show_percent()

    def _show_percent(self) -> None:
        if not self.stage or self.total <= 0:
            return
        if time.monotonic() - self._printed_at < PERCENT_LINE_SECONDS:
            return
        percent = min(self.done * 100 // self.total, 100)
        if percent != self._percent:
            self._percent = percent
            self._print(f"{_label(self)} {percent}%")

    def _print(self, line: str) -> None:
        self._printed_at = time.monotonic()
        print(line, file=self._stream, flush=True)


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
