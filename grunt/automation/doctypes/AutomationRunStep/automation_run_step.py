"""Controller for the ``AutomationRunStep`` child DocType - one step's result in a run."""

from typing import Any

from grunt.document.base import Document


class AutomationRunStep(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    step_type: str | None = None  # Step
    label: str | None = None  # Note
    status: str | None = None  # Status
    duration_ms: int | None = None  # Time (ms)
    message: str | None = None  # Result
    output: Any | None = None  # Output
    traceback: str | None = None  # Traceback

    # end: auto-generated types
