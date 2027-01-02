"""Controller for the ``WorkflowApproval`` DocType."""

from datetime import datetime

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
from grunt.local import session_user


class WorkflowApproval(Document):
    """A decision is made with the workflow's button (:mod:`grunt.workflow.approvals`);
    nobody writes, changes or removes one by hand - System Manager included."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    ref_doctype: str  # Document type
    doc_id: str  # Document ID
    state: str  # State
    action: str  # Action
    round: int  # Round
    user: str  # User
    decision: str | None = None  # Decision
    comment: str | None = None  # Comment
    decided_at: datetime | None = None  # Decided at
    cancelled_at: datetime | None = None  # Cancelled at
    closed_at: datetime | None = None  # Closed at
    dedup_key: str | None = None  # Unique key

    # end: auto-generated types

    async def validate(self) -> None:
        _system_only()

    async def before_delete(self) -> None:
        _system_only()


def _system_only() -> None:
    if session_user() != SYSTEM_USER_ID:
        throw(_("Approvals are recorded only by the workflow"), "PERMISSION_DENIED")
