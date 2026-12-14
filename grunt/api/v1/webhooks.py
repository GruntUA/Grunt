"""Webhook API - management via methods, public receiver via router."""

from typing import Any

from fastapi import HTTPException, Request

from grunt.api.context import whitelist
from grunt.api.router import GruntRouter
from grunt.auth.current import acting_user
from grunt.db.api import GruntDB
from grunt.local import require_session
from grunt.webhook.incoming_service import incoming_webhook_service
from grunt.webhook.service import webhook_service
lazy from grunt.document.api import documents

_db = GruntDB()  # stateless: reads through the context's session

router = GruntRouter(optional_auth=True)


@router.post("/incoming/{slug}")
async def receive_incoming_webhook(slug: str, request: Request) -> dict[str, Any]:
    """Public receiver endpoint. Kept as router for stable external URL."""
    body = await request.body()
    headers = {k.lower(): v for k, v in request.headers.items()}

    result = await incoming_webhook_service.receive(
        slug=slug,
        raw_body=body,
        headers=headers,
    )
    if not result.get("accepted"):
        raise HTTPException(status_code=400, detail=result.get("detail", "Rejected"))
    return {"success": True, **result}


@whitelist(method="POST", perm="grunt.manage_integrations")
async def test_outgoing_webhook(webhook_id: str) -> dict[str, Any]:
    """Send a test payload for an outgoing webhook."""
    user = acting_user()
    result = await webhook_service.test_delivery(require_session(), webhook_id, user.name)
    return result


@whitelist(method="GET", perm="grunt.manage_integrations")
async def list_incoming_logs(webhook_id: str, page: int = 1, per_page: int = 20) -> dict[str, Any]:
    """List recent delivery logs for an incoming webhook."""
    logs = await documents.get_list(
        "IncomingWebhookLog",
        filters={"webhook": webhook_id},
        fields=["name", "slug", "status", "action_taken", "duration_ms", "error", "created_at"],
        order_by="created_at",
        order="desc",
        limit=int(per_page),
        page=int(page),
    )
    total = await _db.count("IncomingWebhookLog", filters={"webhook": webhook_id})
    return {"items": logs, "total": total, "page": int(page), "per_page": int(per_page)}
