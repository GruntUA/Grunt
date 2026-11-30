"""Outgoing Webhook service.

Sends HTTP requests to registered webhook URLs when document events occur -
after the commit, through the outbox (:mod:`grunt.outbox`): the save doesn't wait
on the remote server, a rollback sends nothing, a failed delivery is retried with
a backoff. Every attempt is written to ``WebhookLog``. Method, URL and body
(:mod:`grunt.webhook.request`) are built when the event happens. The body is
signed with HMAC-SHA256 using the webhook secret (if configured).

The ``X-Grunt-Signature`` header contains: ``sha256=<hex_digest>``
Recipients can verify it with their copy of the secret.
"""

import hashlib
import hmac
import json
import time
from typing import Any

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

import grunt.outbox as outbox
from grunt.db.api import GruntDB
from grunt.i18n import _
from grunt.local import require_session, system_context
from grunt.log import log
from grunt.metadata.registry import doctype_registry
lazy from grunt.document.api import documents
lazy from grunt.webhook.doctypes.OutgoingWebhook.outgoing_webhook import OutgoingWebhook
lazy from grunt.webhook.request import JSON, Request, WebhookTemplateError, build

_db = GruntDB()  # stateless: reads through the context's session


class WebhookService:
    async def fire(
        self,
        session: AsyncSession,
        event: str,
        doctype: str,
        doc: dict[str, Any],
    ) -> None:
        """Queue *event* for the matching enabled webhooks - one outbox message
        each, delivered after the commit (:func:`deliver_webhook`)."""
        if await doctype_registry.get_or_none("OutgoingWebhook") is None:
            return

        try:
            async with system_context(session):
                webhooks = await _db.get_all(
                    OutgoingWebhook,
                    filters={"doctype_name": doctype, "event": event, "is_enabled": True},
                    limit=100,
                )
        except Exception:
            return

        if not webhooks:
            return

        for wh in webhooks:
            await self.queue_one(session, wh, event, doctype, doc)

    async def queue_one(
        self,
        session: AsyncSession,
        wh: OutgoingWebhook,
        event: str,
        doctype: str,
        doc: dict[str, Any],
    ) -> bool:
        """Queue one request of webhook *wh* about *doc* (an outbox message,
        delivered after the commit). False - its condition said no, or the
        template gave nothing to send (the WebhookLog shows why)."""
        if wh.condition:
            try:
                from simpleeval import simple_eval

                if not simple_eval(wh.condition, names={"doc": doc}):
                    return False
            except Exception:
                log.warning(
                    "webhook.condition_eval_error",
                    webhook=str(wh.name or ""),
                    condition=wh.condition,
                )
                return False

        try:
            request = await build(wh, event, doctype, doc)
        except WebhookTemplateError as exc:
            # Nothing to send - the log shows why.
            await _write_log(
                session,
                {
                    "webhook": str(wh.name or ""),
                    "event": event,
                    "url": str(wh.url or ""),
                },
                error=str(exc),
            )
            return False
        await outbox.put(
            deliver_webhook,
            {
                "webhook": str(wh.name or ""),
                "event": event,
                "body": request.body,
                "url": request.url,
                "method": request.method,
                "content_type": request.content_type,
            },
            session=session,
        )
        return True

    async def test_delivery(
        self,
        session: AsyncSession,
        webhook_id: str,
        user_email: str,
    ) -> dict[str, Any]:
        """Send a test payload for the given webhook and return the log entry."""
        async with system_context(session):
            wh_data = await OutgoingWebhook.find_doc(webhook_id)

        if not wh_data:
            return {"success": False, "error": _("Webhook not found")}

        event = wh_data.event or "test"
        doctype = wh_data.doctype_name or ""
        try:
            request = await build(
                wh_data, event, doctype, await _sample_doc(session, doctype), is_test=True
            )
        except WebhookTemplateError as exc:
            return {"success": False, "error": str(exc)}

        return await self._send_and_log(
            session=session,
            webhook_id=webhook_id,
            event=event,
            request=request,
            secret=wh_data.secret or "",
            extra_headers=wh_data.headers or "",
            timeout=int(wh_data.timeout or 10),
            is_test=True,
        )

    async def _send_and_log(
        self,
        session: AsyncSession,
        webhook_id: str,
        event: str,
        request: Request,
        secret: str,
        extra_headers: str,
        timeout: int,
        is_test: bool = False,
    ) -> dict[str, Any]:
        """Send a webhook request and write a WebhookLog record. Returns log data."""
        url, payload = request.url, request.body
        headers: dict[str, str] = {"Content-Type": request.content_type}

        if secret:
            sig = hmac.new(
                secret.encode(),
                payload.encode(),
                hashlib.sha256,
            ).hexdigest()
            headers["X-Grunt-Signature"] = f"sha256={sig}"

        if extra_headers:
            try:
                extra = json.loads(extra_headers)
                if isinstance(extra, dict):
                    headers.update({str(k): str(v) for k, v in extra.items()})
            except Exception:
                log.exception("suppressed_error")

        status_code: int | None = None
        response_body: str = ""
        error: str = ""
        success = False
        start = time.monotonic()

        try:
            async with httpx2.AsyncClient(timeout=timeout) as client:
                resp = await client.request(request.method, url, content=payload, headers=headers)
                status_code = resp.status_code
                response_body = resp.text[:4000]
                success = 200 <= resp.status_code < 300
                log.info(
                    "webhook.fired",
                    method=request.method,
                    url=url,
                    status=resp.status_code,
                    is_test=is_test,
                )
        except Exception as exc:
            error = str(exc)
            log.warning("webhook.fire_failed", url=url, error=error, is_test=is_test)

        log_entry: dict[str, Any] = {
            "webhook": webhook_id,
            "event": event,
            "url": url,
            "status_code": status_code,
            "success": success,
            "duration_ms": int((time.monotonic() - start) * 1000),
            "response_body": response_body,
            "is_test": is_test,
        }
        await _write_log(session, log_entry, error=error)
        return {**log_entry, "error": error, "success": success}


async def _write_log(session: AsyncSession, entry: dict[str, Any], *, error: str = "") -> None:
    """A ``WebhookLog`` record, best-effort."""
    if await doctype_registry.get_or_none("WebhookLog") is None:
        return
    try:
        async with system_context(session):
            await documents.new_doc("WebhookLog", {"success": False, **entry, "error": error})
    except Exception:
        log.warning("webhook_log.write_failed", webhook_id=entry.get("webhook"))


async def _sample_doc(session: AsyncSession, doctype: str) -> dict[str, Any]:
    """What a test delivery sends: the latest document of the type, else a stand-in."""
    if doctype and await doctype_registry.get_or_none(doctype) is not None:
        try:
            async with system_context(session):
                rows = await _db.get_all(doctype, order_by="created_at", order="desc", limit=1)
            if rows:
                return dict(rows[0])
        except Exception:
            log.warning("webhook.sample_doc_failed", doctype=doctype, exc_info=True)
    return {"id": "test-doc-id", "name": "test-document", "_test": True}


webhook_service = WebhookService()


class WebhookDeliveryError(Exception):
    """The remote end didn't take the webhook (no answer, or not a 2xx) - retried."""


async def deliver_webhook(message: dict[str, Any]) -> None:
    """Send one queued webhook (an outbox handler) with its current settings - a
    webhook disabled or deleted since is skipped. The attempt is logged and
    committed before a failure is raised, so a retry keeps the history."""
    session = require_session()
    rows = await _db.get_all("OutgoingWebhook", filters={"name": message["webhook"]}, limit=1)
    wh = rows[0] if rows else None
    if wh is None or not wh.is_enabled:
        return
    # No transaction open while the remote server answers.
    await session.commit()
    # Built when the event happened; a notification's (and an older message) has
    # only the body - the webhook's own URL and method then.
    request = Request(
        method=message.get("method") or str(wh.get("request_method") or "POST"),
        url=message.get("url") or str(wh.url),
        body=message["body"],
        content_type=message.get("content_type") or JSON,
    )
    result = await webhook_service._send_and_log(
        session=session,
        webhook_id=message["webhook"],
        event=message["event"],
        request=request,
        secret=wh.secret or "",
        extra_headers=wh.headers or "",
        timeout=int(wh.timeout or 10),
        is_test=False,
    )
    await session.commit()
    if not result["success"]:
        raise WebhookDeliveryError(result.get("error") or f"HTTP {result.get('status_code')}")
