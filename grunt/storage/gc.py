"""Storage garbage collection and integrity check.

A ``File`` row going away never touches disk (other rows may share its blob,
and the trash may restore it). Instead :func:`collect_garbage` drops blobs no
``File`` row - nor a ``File`` snapshot still in the trash (DeletedDocument) -
refers to, once they are older than a grace period: a blob is written before
its row exists, and a re-upload of known content freshens the blob's mtime,
so a collection racing an upload leaves it alone.

Blobs moved to cloud storage (grunt.storage.cloud.files) are collected there
the same way, and the local cache of fetched copies is trimmed.
"""

import asyncio
import hashlib
import json
import time
from typing import Any

from grunt.db.api import GruntDB
from grunt.i18n import _
from grunt.local import require_session
from grunt.log import log
from grunt.storage.backends import CHUNK_SIZE, get_storage_backend
lazy from grunt.progress import Progress
lazy from grunt.storage.cloud.files import collect_remote_garbage, remote_listing

_db = GruntDB()  # stateless: reads through the context's session

GRACE_SECONDS = 3600


async def referenced_keys() -> set[str]:
    """Content hashes still needed: live ``File`` rows + unrestored trashed ones."""
    keys = set(
        await _db.get_all(
            "File", filters={"content_hash__isnull": False}, pluck="content_hash", limit=None
        )
    )
    trashed = await _db.get_all(
        "DeletedDocument",
        filters={"deleted_doctype": "File", "restored": 0},
        pluck="data",
        limit=None,
    )
    for data in trashed:
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                continue
        if isinstance(data, dict) and data.get("content_hash"):
            keys.add(data["content_hash"])
    return keys


async def collect_garbage(
    grace_seconds: int = GRACE_SECONDS, progress: Progress | None = None
) -> dict[str, Any]:
    """Delete unreferenced blobs (and their previews) and abandoned uploads.

    Call it with the site's session bound; the transaction is closed before
    the disk work so a worker's ``BEGIN IMMEDIATE`` doesn't hold the write lock.
    *progress* counts the unreferenced blobs.
    """
    storage = get_storage_backend()
    cutoff = time.time() - grace_seconds
    if progress:
        progress.set(stage=_("Listing stored files"))
    candidates = await asyncio.to_thread(
        lambda: {key for key, mtime in storage.iter_keys() if mtime < cutoff}
    )
    keep = await referenced_keys()
    await require_session().commit()

    unreferenced = candidates - keep
    if progress:
        progress.set(stage=_("Deleting unreferenced files"), total=len(unreferenced))
    freed = freed_bytes = 0
    for key in unreferenced:
        if progress:
            progress.advance(1)
        path = storage.path(key)
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        if stat.st_mtime >= cutoff:  # re-uploaded meanwhile
            continue
        await storage.delete(key)
        freed += 1
        freed_bytes += stat.st_size
    if progress:
        progress.set(stage=_("Removing abandoned uploads"))
    tmp_removed = await asyncio.to_thread(storage.sweep_tmp, cutoff)

    report = {"freed_blobs": freed, "freed_bytes": freed_bytes, "tmp_removed": tmp_removed}

    if progress:
        progress.set(stage=_("Cleaning cloud storage"))
    report |= await collect_remote_garbage(grace_seconds)
    log.info("storage.gc", **report)
    return report


def _sha256(path, progress: Progress | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK_SIZE):
            digest.update(chunk)
            if progress:
                progress.advance(len(chunk))
    return digest.hexdigest()


def _size(path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


async def verify(rehash: bool = False, progress: Progress | None = None) -> dict[str, list[str]]:
    """Find ``File`` rows whose blob is missing, unreferenced blobs, and - with
    *rehash* - blobs whose bytes no longer match their name (disk corruption).
    *progress* follows the re-hashing in bytes.
    """

    storage = get_storage_backend()
    if progress:
        progress.set(stage=_("Checking File records"))
    rows = await _db.get_all("File", fields=["name", "content_hash", "storage_remote"], limit=None)
    await require_session().commit()

    # Blobs moved to cloud storage are checked against its listing.
    in_remote: dict[str, set[str]] = {}
    for remote in {r.storage_remote for r in rows if r.storage_remote}:
        in_remote[remote] = await remote_listing(remote)

    def present(r) -> bool:
        key = r["content_hash"]
        if not key:
            return False
        if r["storage_remote"]:
            return key in in_remote[r["storage_remote"]] or storage.path(key).exists()
        return storage.path(key).exists()

    missing = [str(r.name) for r in rows if not present(r)]
    on_disk = await asyncio.to_thread(lambda: [key for key, _ in storage.iter_keys()])
    referenced = {r.content_hash for r in rows if r.content_hash}
    unreferenced = sorted(set(on_disk) - referenced)
    corrupt: list[str] = []
    if rehash:
        if progress:
            sizes = await asyncio.to_thread(lambda: sum(_size(storage.path(k)) for k in on_disk))
            progress.set(stage=_("Re-hashing stored files"), total=sizes)
        for key in on_disk:
            if await asyncio.to_thread(_sha256, storage.path(key), progress) != key:
                corrupt.append(key)
    return {"missing": missing, "unreferenced": unreferenced, "corrupt": corrupt}
