"""A controller module with ``from __future__ import annotations`` - its
annotations are strings (test_typed_children)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from grunt.document.base import Document

if TYPE_CHECKING:  # not defined at run time

    class FutNamed(Document):
        """Named by ``FutOrder`` only."""


class FutLine(Document):
    qty: int | None = None


class FutOrder(Document):
    lines: list[FutLine] = []
    named: list[FutNamed] = []
    notes: list[dict] = []
