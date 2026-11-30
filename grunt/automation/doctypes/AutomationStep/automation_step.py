"""Controller for the ``AutomationStep`` child DocType - a step of an automation."""

from typing import Any

from grunt.document.base import Document


class AutomationStep(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    step_type: str  # Step
    label: str | None = None  # Note
    condition: str | None = None  # Only if (Python)
    params: dict[str, Any] | None = None  # Parameters

    # end: auto-generated types
