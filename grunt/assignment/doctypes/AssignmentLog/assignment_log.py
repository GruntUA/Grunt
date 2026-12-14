"""AssignmentLog DocType controller."""

from datetime import datetime
from typing import Any

from grunt.api.context import whitelist
from grunt.document.base import Document
from grunt.log import log
lazy from grunt.document.api import documents


class AssignmentLog(Document):
    """AssignmentLog DocType controller."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    rule_id: str | None = None  # Rule ID
    doctype_affected: str  # DocType Affected
    document_id: str  # Document ID
    assigned_to: str  # Assigned To
    assignment_method: str  # Assignment Method
    status: str | None = None  # Status
    error_message: str | None = None  # Error Message
    filters_matched: bool | None = None  # Filters Matched
    timestamp: datetime | None = None  # Timestamp

    # end: auto-generated types

    @classmethod
    async def record(
        cls,
        *,
        rule_id: str | None,
        doctype_affected: str,
        document_id: str,
        assigned_to: str,
        assignment_method: str,
        status: str,
        error_message: str | None = None,
        filters_matched: bool = True,
    ) -> None:
        """Зберегти запис про призначення в AssignmentLog.

        Caller must already have an active grunt context - see AssignmentService.

        Args:
            rule_id: ID правила AssignmentRule (або None).
            doctype_affected: Назва DocType, для якого відбулось призначення.
            document_id: ID документа.
            assigned_to: Email або ID користувача.
            assignment_method: "user" або "role".
            status: "Success" або "Error".
            error_message: Опис помилки (якщо status == "Error").
            filters_matched: Чи збіглися фільтри правила.
        """

        log_doc: dict[str, Any] = {
            "rule_id": rule_id,
            "doctype_affected": doctype_affected,
            "document_id": document_id,
            "assigned_to": assigned_to,
            "assignment_method": assignment_method,
            "status": status,
            "error_message": error_message,
            "filters_matched": filters_matched,
        }

        try:
            await documents.bulk_insert("AssignmentLog", [log_doc])
        except Exception as exc:
            log.exception("assignment.log_error", exc_info=exc)


# Whitelisted API


@whitelist(method="GET")
async def list_logs(
    doctype: str | None = None,
    document_id: str | None = None,
    assigned_to: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List assignment logs with filters."""
    filters: dict[str, Any] = {}
    if doctype:
        filters["doctype_affected"] = doctype
    if document_id:
        filters["document_id"] = document_id
    if assigned_to:
        filters["assigned_to"] = assigned_to
    if status:
        filters["status"] = status

    logs = await documents.get_list(
        "AssignmentLog",
        filters=filters,
        limit=int(limit),
        order_by="timestamp",
        order="desc",
    )
    total = await documents.count("AssignmentLog", filters=filters)

    return {"data": logs, "count": total}
