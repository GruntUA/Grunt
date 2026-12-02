"""Controller for the ``AutomationRun`` DocType - the log of one automation run."""

from datetime import datetime

from grunt.automation.doctypes.AutomationRunStep.automation_run_step import AutomationRunStep
from grunt.document.base import Document


class AutomationRun(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    automation: str  # Automation
    status: str | None = None  # Status
    trigger: str | None = None  # Trigger
    ref_doctype: str | None = None  # Document type
    doc_name: str | None = None  # Document
    run_as: str | None = None  # Run as
    depth: int | None = None  # Depth
    duration_ms: int | None = None  # Time (ms)
    resume_at: datetime | None = None  # Goes on at
    error: str | None = None  # Error
    steps: list[AutomationRunStep] = []  # Steps

    # end: auto-generated types
