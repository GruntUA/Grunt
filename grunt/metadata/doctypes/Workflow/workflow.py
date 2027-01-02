"""Controller for the ``Workflow`` DocType."""

from typing import Any

from grunt.document.base import Document
from grunt.metadata.doctype import WorkflowTransition as RuntimeTransition
from grunt.metadata.doctypes.WorkflowState.workflow_state import WorkflowState
from grunt.metadata.doctypes.WorkflowTransition.workflow_transition import WorkflowTransition
lazy from grunt.workflow.approvals import validate_workflow


class Workflow(Document):
    """DocType controller for Workflow."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    document_type: str  # DocType
    is_active: bool | None = None  # Active
    workflow_state_field: str | None = None  # State field
    positions: Any | None = None  # Node positions
    is_standard: bool | None = None  # Standard
    app: str | None = None  # App
    states: list[WorkflowState] = []  # States
    transitions: list[WorkflowTransition] = []  # Transitions

    # end: auto-generated types

    async def validate(self) -> None:
        rows = [RuntimeTransition.model_validate(t) for t in self._rows().get("transitions") or []]
        await validate_workflow(str(self.document_type), rows)
