"""Dialect dump / restore: credentials, failures and a restore that can't finish."""

import re
import shutil
import sqlite3
import subprocess
from compression import zstd
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from grunt.db.dialects import PostgresDialect, SqliteDialect
from grunt.db.dialects import sqlite as sqlite_dialect
from grunt.db.dialects.archive import BackupError
from grunt.i18n import _
from grunt.progress import Progress, TaskCancelledError

PG_URL = make_url("postgresql+asyncpg://grunt:s3cret@db.local:5432/site")


@pytest.fixture
def pg_tools(monkeypatch):
    calls: list[dict] = []
    outcome = {"returncode": 0, "stderr": ""}

    def run(args, **kwargs):
        calls.append({"args": args, **kwargs})
        return subprocess.CompletedProcess(args, outcome["returncode"], "", outcome["stderr"])

    monkeypatch.setattr(shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(subprocess, "run", run)
    return calls, outcome


def test_postgres_password_never_reaches_the_arguments(pg_tools, tmp_path):
    calls, _ = pg_tools
    PostgresDialect().dump(PG_URL, tmp_path / "x.pgdump", 9, Progress("", user=None))
    PostgresDialect().restore_dump(PG_URL, tmp_path / "x.pgdump", tmp_path)

    for call in calls:
        assert not any("s3cret" in str(arg) for arg in call["args"])
        assert call["env"]["PGPASSWORD"] == "s3cret"
        assert call["args"][-1] == "postgresql://grunt@db.local:5432/site"


def test_postgres_client_failure_is_a_backup_error(pg_tools, tmp_path):
    _, outcome = pg_tools
    outcome.update(returncode=1, stderr="pg_dump: error: connection refused\n")
    with pytest.raises(BackupError, match="connection refused"):
        PostgresDialect().dump(PG_URL, tmp_path / "x.pgdump", 9, Progress("", user=None))


def test_postgres_restore_keeps_the_current_database_aside(pg_tools, tmp_path):
    calls, _ = pg_tools
    PostgresDialect().restore_dump(PG_URL, tmp_path / "x.pgdump", tmp_path)

    (dump, restore) = (call["args"] for call in calls)
    assert dump[0] == "pg_dump" and str(tmp_path / "database.pgdump") in dump
    assert restore[0] == "pg_restore" and "--single-transaction" in restore


def test_postgres_restore_stops_when_the_aside_dump_fails(pg_tools, tmp_path):
    calls, outcome = pg_tools
    outcome.update(returncode=1, stderr="pg_dump: error: disk full\n")
    with pytest.raises(BackupError, match="disk full"):
        PostgresDialect().restore_dump(PG_URL, tmp_path / "x.pgdump", tmp_path)
    assert [call["args"][0] for call in calls] == ["pg_dump"]


def test_postgres_missing_client_is_a_backup_error(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda tool: None)
    message = _("%(tool)s not found; install the PostgreSQL client") % {"tool": "pg_dump"}
    with pytest.raises(BackupError, match=re.escape(message)):
        PostgresDialect().restore_dump(PG_URL, tmp_path / "x.pgdump", tmp_path)


def _sqlite_site(tmp_path: Path) -> tuple[Path, Path]:
    db = tmp_path / "grunt.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES ('live')")
    conn.close()
    dump = tmp_path / "set.sqlite.zst"
    with zstd.open(dump, "wb") as out:
        out.write(db.read_bytes())
    return db, dump


def test_sqlite_corrupt_archive_is_a_backup_error(tmp_path):
    db, _ = _sqlite_site(tmp_path)
    broken = tmp_path / "broken.sqlite.zst"
    broken.write_bytes(b"not zstd at all")
    aside = tmp_path / "aside"
    aside.mkdir()
    with pytest.raises(BackupError):
        SqliteDialect().restore_dump(make_url(f"sqlite:///{db}"), broken, aside)
    assert db.exists()


def test_sqlite_failed_swap_puts_the_live_database_back(tmp_path, monkeypatch):
    db, dump = _sqlite_site(tmp_path)
    aside = tmp_path / "aside"
    aside.mkdir()
    real_move = shutil.move

    def move(src, dst):
        if Path(src).name == "restored.sqlite":
            raise OSError("disk full")
        return real_move(src, dst)

    monkeypatch.setattr(shutil, "move", move)
    message = _("The restore failed, the database was left as it was: %(error)s")
    with pytest.raises(BackupError, match=re.escape(message % {"error": "disk full"})):
        SqliteDialect().restore_dump(make_url(f"sqlite:///{db}"), dump, aside)

    assert db.exists() and not (aside / "grunt.db").exists()
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT v FROM t").fetchone() == ("live",)


class _WritingProgress:
    """Writes to the live database on every copy step, like a busy site does."""

    def __init__(self, db: Path):
        self.db = db
        self.done = 0
        self.steps = 0
        self.stages = 0

    def set(self, *, done: int | None = None, stage: str | None = None) -> None:
        if done is not None:
            self.done = done
        if stage is not None:
            self.stages += 1
            return
        if self.stages != 1:  # past the copy: the check and the compression
            return
        if self.steps < 50:  # bounded, so a restarting copy still ends
            self.steps += 1
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("INSERT INTO t VALUES ('during')")

    def advance(self, amount: int) -> None:
        self.done += amount


def test_sqlite_dump_is_not_restarted_by_concurrent_writes(tmp_path):
    db = tmp_path / "grunt.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA page_size = 512")
        conn.execute("PRAGMA journal_mode = WAL")
        with conn:
            conn.execute("CREATE TABLE t (v TEXT)")
            # well over 4096 pages, so a stepped copy would take several steps
            conn.executemany("INSERT INTO t VALUES (?)", [("x" * 400,)] * 6000)
            conn.execute("INSERT INTO t VALUES ('live')")
    dump = tmp_path / "set.sqlite.zst"
    progress = _WritingProgress(db)

    SqliteDialect().dump(make_url(f"sqlite:///{db}"), dump, 3, progress)

    assert progress.steps == 1  # one pass, not a copy restarted by each write
    restored = tmp_path / "restored.sqlite"
    restored.write_bytes(zstd.decompress(dump.read_bytes()))
    with closing(sqlite3.connect(restored)) as conn:
        assert conn.execute("SELECT count(*) FROM t WHERE v = 'live'").fetchone() == (1,)


def _checked_db(tmp_path: Path) -> Path:
    db = tmp_path / "checked.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.executemany(
            "INSERT INTO t VALUES (?)", [(f"{i:05}" + "x" * 400,) for i in range(5000)]
        )
        conn.execute("CREATE INDEX t_v ON t (v)")
    return db


class _Recorder(Progress):
    def __init__(self) -> None:
        super().__init__("", user=None)
        self.seen: list[int] = []

    def set(self, **changes) -> None:
        super().set(**changes)
        self.seen.append(self.done)


def test_sqlite_check_reports_its_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_dialect, "_CHECK_STEP", 100)
    db = _checked_db(tmp_path)
    size = db.stat().st_size
    progress = _Recorder()
    progress.done = 7  # what earlier parts have done stays counted

    assert sqlite_dialect._quick_check(db, progress) == "ok"

    assert progress.seen == sorted(progress.seen)
    assert len({done for done in progress.seen if 7 < done < 7 + size}) > 5
    assert progress.done == 7 + size


def test_sqlite_check_finds_a_damaged_page(tmp_path):
    db = _checked_db(tmp_path)
    with db.open("r+b") as f:
        f.seek(db.stat().st_size // 2 // 4096 * 4096)
        f.write(b"\xff" * 4096)
    assert sqlite_dialect._quick_check(db, Progress("", user=None)) != "ok"


def test_sqlite_check_of_a_damaged_header_is_an_answer(tmp_path):
    db = _checked_db(tmp_path)
    with db.open("r+b") as f:
        f.write(b"\xff" * 100)
    assert "not a database" in sqlite_dialect._quick_check(db, Progress("", user=None))


def test_sqlite_check_can_be_cancelled(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_dialect, "_CHECK_STEP", 100)

    class Cancelled(Progress):
        def set(self, **changes) -> None:
            self.cancelled = True  # pressed while the check runs
            super().set(**changes)

    with pytest.raises(TaskCancelledError):
        sqlite_dialect._quick_check(_checked_db(tmp_path), Cancelled("", user=None))


def test_sqlite_dump_fills_its_estimate(tmp_path):
    db = _checked_db(tmp_path)
    url = make_url(f"sqlite:///{db}")
    progress = Progress("", user=None)
    SqliteDialect().dump(url, tmp_path / "set.sqlite.zst", 3, progress)
    assert progress.done == SqliteDialect().dump_estimate(url).read


def test_sqlite_estimate_counts_pages_still_in_the_wal(tmp_path):
    db = tmp_path / "grunt.db"
    url = make_url(f"sqlite:///{db}")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        with conn:
            conn.execute("CREATE TABLE t (v TEXT)")
            conn.executemany("INSERT INTO t VALUES (?)", [("x" * 400,)] * 2000)
        estimate = SqliteDialect().dump_estimate(url).read
        assert estimate > 3 * db.stat().st_size  # the open connection keeps the WAL
        progress = Progress("", user=None)
        SqliteDialect().dump(url, tmp_path / "set.sqlite.zst", 3, progress)
    assert progress.done == estimate


def test_postgres_client_gets_libpq_parameters_only(pg_tools, tmp_path):
    calls, _ = pg_tools
    url = make_url(
        "postgresql+asyncpg://grunt:s3cret@db.local/site"
        "?ssl=require&prepared_statement_cache_size=0&application_name=grunt"
    )
    PostgresDialect().dump(url, tmp_path / "x.pgdump", 9, Progress("", user=None))
    conninfo = make_url(calls[0]["args"][-1])
    # ssl (asyncpg) -> sslmode (libpq); driver-only options dropped
    assert dict(conninfo.query) == {"sslmode": "require", "application_name": "grunt"}
