"""Startup - fixture loading utilities for DocTypes and Workspaces."""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.fixtures import apply_doctype_fixture, read_fixture_dir
from grunt.log import log
from grunt.standard_records import apply_records

_GRUNT_ROOT = Path(__file__).parent.parent  # grunt/startup/../ = grunt/


async def load_core_fixtures(session: AsyncSession, eng: AsyncEngine) -> None:
    """Load seed fixtures from grunt/*/fixtures/*.json (core module data).

    Scans all grunt/<module>/fixtures/ directories (and their sub-folders) and applies records
    that don't yet exist in the database, then the core standard records
    (grunt/<module>/records/). Safe to call repeatedly.
    """
    for fixtures_dir in sorted(_GRUNT_ROOT.glob("*/fixtures")):
        for batch in read_fixture_dir(fixtures_dir):
            try:
                written = await apply_doctype_fixture(
                    batch.doctype, batch.records, session, eng, sync=batch.sync
                )
                if written:
                    log.info(
                        "startup.core_fixture_applied",
                        file=batch.label,
                        doctype=batch.doctype,
                        count=written,
                    )
            except Exception as e:
                log.warning("startup.core_fixture_failed", file=batch.label, error=str(e))

    count = await apply_records("grunt", session, eng)
    if count:
        log.info("startup.standard_records_applied", app="grunt", count=count)
