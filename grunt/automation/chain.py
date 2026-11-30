"""Which automations the current code runs inside of.

The runner sets it while an automation's steps run; the dispatcher reads it to
keep an automation from setting itself off and to cut a chain of automations
setting each other off (:data:`grunt.automation.dispatch.MAX_DEPTH`).
"""

from contextvars import ContextVar

chain: ContextVar[tuple[str, ...]] = ContextVar("grunt_automation_chain", default=())


def current_chain() -> tuple[str, ...]:
    return chain.get()
