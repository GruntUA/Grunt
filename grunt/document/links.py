"""Document Links service - automatic backlinks between documents.

When a document with a Link field is saved, backlinks are created/updated
in the grunt_doc_link table. This allows querying "which documents reference
this one" efficiently.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from grunt.errors import not_found
from grunt.i18n import _
from grunt.log import log
from grunt.metadata.registry import doctype_registry


class LinkService:
    """Manages document backlinks."""

    async def sync_links(
        self,
        session: AsyncSession,
        doctype: str,
        doc_id: str,
        doc: dict[str, Any],
    ) -> int:
        """Sync document links after a save - delete old links, insert new ones.

        Scans all Link fields in the DocType and creates backlink records
        for any non-empty Link values.

        Returns the number of links created.
        """
        doclink_dt = await doctype_registry.get_meta("DocLink")
        if doclink_dt is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": "DocLink"})
        table = doclink_dt.table
        dt = await doctype_registry.get_meta(doctype)
        if dt is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})

        # Delete existing links from this source document
        await session.execute(
            delete(table).where(
                and_(
                    table.c.source_doctype == doctype,
                    table.c.source_id == doc_id,
                )
            )
        )

        # Find all Link fields and create new backlinks
        count = 0
        for field in dt.fields:
            if not field.has_trait("link"):
                continue
            target_id = doc.get(field.fieldname)
            if not target_id:
                continue
            target_doctype = field.options  # Link field's options = target DocType
            if not target_doctype:
                continue

            link_name = f"{doctype}-{doc_id}-{field.fieldname}"

            now = datetime.now(UTC)
            await session.execute(
                table.insert().values(
                    name=link_name,
                    owner="system",
                    created_at=now,
                    modified_at=now,
                    modified_by="system",
                    source_doctype=doctype,
                    source_id=doc_id,
                    target_doctype=target_doctype,
                    target_id=str(target_id),
                    link_fieldname=field.fieldname,
                )
            )
            count += 1

        if count:
            await session.flush()
            log.debug("links.synced", doctype=doctype, doc_id=doc_id, links=count)

        return count

    async def get_backlinks(
        self,
        session: AsyncSession,
        doctype: str,
        doc_id: str,
    ) -> list[dict[str, str]]:
        """Get all documents that link to a specific document.

        Returns a list of dicts with source_doctype, source_id, link_fieldname.
        """
        dt_doc_link = await doctype_registry.get_meta("DocLink")
        if dt_doc_link is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": "DocLink"})
        table = dt_doc_link.table
        stmt = (
            select(table)
            .where(table.c.target_doctype == doctype)
            .where(table.c.target_id == doc_id)
            .order_by(table.c.source_doctype, table.c.created_at.desc())
        )
        result = await session.execute(stmt)
        rows = result.mappings().all()

        return [
            {
                "source_doctype": r["source_doctype"],
                "source_id": r["source_id"],
                "link_fieldname": r["link_fieldname"],
            }
            for r in rows
        ]

    async def delete_links(
        self,
        session: AsyncSession,
        doctype: str,
        doc_id: str,
    ) -> None:
        """Remove all links from and to a document (on delete)."""
        dt_doc_link = await doctype_registry.get_meta("DocLink")
        if dt_doc_link is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": "DocLink"})
        table = dt_doc_link.table

        # Links FROM this document
        await session.execute(
            delete(table).where(
                and_(
                    table.c.source_doctype == doctype,
                    table.c.source_id == doc_id,
                )
            )
        )
        # Links TO this document
        await session.execute(
            delete(table).where(
                and_(
                    table.c.target_doctype == doctype,
                    table.c.target_id == doc_id,
                )
            )
        )


link_service = LinkService()
