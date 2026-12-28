"""`grunt.cli.progress`: the terminal mirror of a long command's Progress."""

import asyncio
import io

import pytest

from grunt.cli import progress as cli_progress_module
from grunt.cli.progress import cli_progress


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_without_a_terminal_one_line_per_stage():
    out = io.StringIO()
    async with cli_progress("Backup", stream=out) as p:
        p.set(stage="Preparing")
        p.set(total=10, steps=2)
        p.set(step=1)
        p.set(stage="Copying")
        p.advance(5)
        p.set(stage="Copying")  # the same stage again: no new line
        await asyncio.to_thread(p.set, step=2, stage="Archiving")  # from the worker thread
        p.advance(5)
    assert out.getvalue().splitlines() == ["Preparing", "Copying (1/2)", "Archiving (2/2)"]


@pytest.mark.asyncio
async def test_without_a_stage_nothing_is_printed():
    out = io.StringIO()
    async with cli_progress("Backup", stream=out) as p:
        p.set(total=3)
        p.advance(3)
    assert out.getvalue() == ""


@pytest.mark.asyncio
async def test_in_a_terminal_a_bar_with_stage_and_bytes():
    out = _Tty()
    async with cli_progress("Backup", stream=out) as p:
        p.set(stage="Archiving", total=2048)
        p.advance(1024)
        await asyncio.sleep(0.3)  # a refresh
    text = out.getvalue()
    assert "Archiving" in text
    assert "KB" in text or "kB" in text


@pytest.mark.asyncio
async def test_in_a_terminal_an_unknown_size_pulses():
    out = _Tty()
    async with cli_progress("Backup", stream=out) as p:
        p.set(stage="Dumping the database")  # pg_dump: no total
        await asyncio.sleep(0.3)
    assert "Dumping the database" in out.getvalue()


@pytest.mark.asyncio
async def test_an_error_in_the_work_propagates():
    with pytest.raises(RuntimeError, match="disk full"):
        async with cli_progress("Backup", stream=_Tty()) as p:
            p.set(stage="Archiving")
            raise RuntimeError("disk full")


@pytest.mark.asyncio
async def test_in_a_terminal_a_count_shows_done_of_total():
    out = _Tty()
    async with cli_progress("Thumbnails", unit=None, stream=out) as p:
        p.set(total=10)
        p.advance(3)
        await asyncio.sleep(0.3)
    assert "3/10" in out.getvalue()


@pytest.mark.asyncio
async def test_without_a_terminal_a_long_stage_repeats_with_the_percentage(monkeypatch):
    monkeypatch.setattr(cli_progress_module, "PERCENT_LINE_SECONDS", 0)
    out = io.StringIO()
    async with cli_progress("Backup", stream=out) as p:
        p.set(total=200, steps=2, step=1)
        p.set(stage="Checking")
        p.advance(90)
        p.advance(1)  # still 45%: no new line
        p.set(done=100)
    assert out.getvalue().splitlines() == [
        "Checking (1/2)",
        "Checking (1/2) 45%",
        "Checking (1/2) 50%",
    ]
