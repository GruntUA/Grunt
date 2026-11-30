import asyncio
from typing import Any

from grunt.db.session import async_session_factory
from grunt.log import log
from grunt.notification.service import notification_service
from grunt.tasks.broker import task


@task
async def evaluate_notification_rules_task(
    event: str,
    doctype: str,
    doc: dict[str, Any],
    user_email: str,
    extra: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
) -> None:
    """Background task to evaluate notification rules.

    Creates its own database session to avoid sharing with the main request.
    """
    try:
        async with async_session_factory() as session:
            await notification_service.evaluate_rules(
                session=session,
                event=event,
                doctype=doctype,
                doc=doc,
                user_email=user_email,
                extra=extra,
                before=before,
            )
            await session.commit()
    except asyncio.CancelledError:
        log.debug("notification.task_cancelled", trigger_event=event, doctype=doctype)
    except Exception:
        log.error("notification.task_error", exc_info=True, trigger_event=event, doctype=doctype)
