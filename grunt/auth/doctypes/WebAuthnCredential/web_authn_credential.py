"""WebAuthnCredential DocType controller + passkey self-management endpoints.

The register / authenticate ceremonies live in
:class:`grunt.auth.providers.webauthn.WebAuthnProvider` (driven through
``/api/v1/auth/webauthn/...``). What is left here is the CRUD a signed-in user
needs to *manage* the passkeys they already have.
"""

from datetime import UTC, datetime
from typing import Any

from grunt.api.context import whitelist
from grunt.auth.current import acting_user
from grunt.db.api import GruntDB
from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
from grunt.log import log
lazy from grunt.document.api import documents

_db = GruntDB()  # stateless: reads through the context's session


class WebAuthnCredential(Document):
    """Controller for WebAuthnCredential.

    Rows are created by the WebAuthn provider after a verified attestation -
    never through the generic form - so there is no create-time validation to
    do here beyond what the metadata enforces.
    """

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    user: str  # User
    label: str | None = None  # Name
    last_used_at: datetime | None = None  # Last used
    backed_up: bool | None = None  # Synced
    credential_id: str | None = None  # Credential ID
    public_key: str | None = None  # Public key
    sign_count: int | None = None  # Signature counter
    aaguid: str | None = None  # AAGUID
    transports: str | None = None  # Transports

    # end: auto-generated types


def _row_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": row["name"],
        "label": row.get("label") or "Passkey",
        "last_used_at": row.get("last_used_at"),
        "backed_up": bool(row.get("backed_up")),
        "transports": [t for t in (row.get("transports") or "").split(",") if t],
        "created_at": row.get("created_at"),
    }


async def _owned_passkey(name: str, user_id: str) -> str:
    """Return the passkey id if it belongs to *user_id*, else raise 404."""
    rows = await documents.get_list(
        "WebAuthnCredential",
        filters={"name": name, "user": user_id},
        fields=["name"],
        limit=1,
    )
    if not rows:
        throw(_("Passkey not found"), "NOT_FOUND")
    return rows[0]["name"]


@whitelist(method="GET", portal=True)
async def list_my_passkeys() -> list[dict[str, Any]]:
    """Passkeys registered by the current user."""
    current = acting_user()
    rows = await documents.get_list(
        "WebAuthnCredential",
        filters={"user": current.id},
        fields=["name", "label", "last_used_at", "backed_up", "transports", "created_at"],
        order_by="created_at desc",
        limit=100,
    )
    return [_row_view(r) for r in rows]


@whitelist(method="POST", portal=True)
async def rename_passkey(name: str, label: str) -> bool:
    """Rename one of the current user's passkeys."""
    current = acting_user()
    assert current.id is not None
    label = (label or "").strip()
    if not label:
        throw(_("Label is required"), "VALIDATION_ERROR")
    # Ownership is checked by _owned_passkey; the role grants no `write`
    # (credentials change only through these endpoints), so the field is set
    # past the role rules.
    await _db.set_value(
        "WebAuthnCredential", await _owned_passkey(name, current.id), "label", label
    )
    return True


@whitelist(method="DELETE", portal=True)
async def delete_passkey(name: str) -> bool:
    """Remove one of the current user's passkeys."""
    current = acting_user()
    assert current.id is not None
    target = await _owned_passkey(name, current.id)
    await documents.delete_doc("WebAuthnCredential", target)
    log.info("webauthn.passkey_removed", user=current.email, credential=target)
    return True


@whitelist(method="POST", portal=True)
async def touch_passkey(name: str) -> bool:
    """Update ``last_used_at`` (used by the frontend after a successful ceremony)."""
    current = acting_user()
    assert current.id is not None
    await _db.set_value(  # ownership checked; see rename_passkey
        "WebAuthnCredential",
        await _owned_passkey(name, current.id),
        "last_used_at",
        datetime.now(UTC),
    )
    return True
