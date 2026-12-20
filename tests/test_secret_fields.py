"""Secret fields (``Field.is_secret``) stay inside the system - review of #495:
restore without required secrets, link previews, quick export, the search
index, fixture sync and unsigned webhooks."""

import pytest

_VAULT = {
    "name": "SfVault",
    "label": "Sf Vault",
    "module": "core",
    "autoname": "field:code",
    "title_field": "token",
    "show_preview_popup": True,
    "fields": [
        {"fieldname": "code", "label": "Code", "fieldtype": "Data", "required": True},
        {"fieldname": "label", "label": "Label", "fieldtype": "Data", "in_preview": True},
        {"fieldname": "token", "label": "Token", "fieldtype": "Data", "secret": True},
        {"fieldname": "client_secret", "label": "Client secret", "fieldtype": "Password",
         "required": True},
        {"fieldname": "rows", "label": "Rows", "fieldtype": "Table", "options": "SfVaultRow"},
        {"fieldname": "hidden_rows", "label": "Hidden rows", "fieldtype": "Table",
         "options": "SfVaultRow", "secret": True},
    ],
}  # fmt: skip

_ROW = {
    "name": "SfVaultRow",
    "label": "Sf Vault Row",
    "module": "core",
    "is_child": True,
    "fields": [
        {"fieldname": "label", "label": "Label", "fieldtype": "Data"},
        {"fieldname": "key", "label": "Key", "fieldtype": "Data", "secret": True},
    ],
}


@pytest.fixture
async def vault(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**_ROW, "__is_new": True})
    await save_doctype(doctype_data={**_VAULT, "__is_new": True})
    await ctx.new_doc(
        "SfVault",
        {
            "code": "v1",
            "label": "Vault one",
            "token": "tok-123",
            "client_secret": "cs",
            "rows": [{"label": "a", "key": "k-a"}],
            "hidden_rows": [{"label": "h"}],
        },
    )
    await ctx.db._session().commit()


async def test_restore_without_a_required_secret(ctx, vault):
    from grunt.activity.doctypes.DeletedDocument.deleted_document import restore

    await ctx.delete_doc("SfVault", "v1")
    await ctx.db._session().commit()
    [snap] = await ctx.get_list(
        "DeletedDocument", filters={"deleted_doctype": "SfVault"}, fields=["name", "data"]
    )
    assert "hidden_rows" not in snap["data"]  # a secret Table is left out whole

    await restore(snap["name"])
    await ctx.db._session().commit()

    row = await ctx.db.get_value("SfVault", "v1", ["label", "client_secret"], as_dict=True)
    assert row["label"] == "Vault one"
    assert not row["client_secret"]


async def test_preview_never_shows_a_secret_title(ctx, vault):
    from grunt.api.v1.document.meta import get_preview

    preview = await get_preview("SfVault", "v1")

    assert preview is not None
    assert preview["title"] == "v1"
    assert "tok-123" not in str(preview)


async def test_quick_export_leaves_out_secrets(ctx, vault):
    from grunt.io.doctypes.DataImport.data_import import DataImport

    content, _name = await DataImport.export_doctype("SfVault")

    text = content.decode("utf-8-sig")
    assert "Vault one" in text
    assert "tok-123" not in text
    assert "cs" not in text.split("\n", 1)[1]


async def test_secret_fields_are_not_searchable(ctx, vault):
    from grunt.metadata.registry import doctype_registry
    from grunt.search.service import _build_content

    dt = await doctype_registry.get("SfVault")

    content = _build_content(dt, {"name": "v1", "label": "Vault one", "token": "tok-123"})

    assert "Vault one" in content
    assert "tok-123" not in content


async def test_fixture_sync_compares_and_keeps_secrets(ctx, vault, db_session, engine):
    from grunt.fixtures import apply_doctype_fixture

    same = {"name": "v1", "code": "v1", "label": "Vault one", "token": "tok-123"}
    assert await apply_doctype_fixture("SfVault", [same], db_session, engine, sync=True) == 0

    changed_row = {"name": "v1", "rows": [{"label": "a2"}]}
    assert await apply_doctype_fixture("SfVault", [changed_row], db_session, engine, sync=True)
    await db_session.commit()

    doc = await ctx.get_doc("SfVault", "v1")
    assert doc["rows"][0]["label"] == "a2"
    assert doc["rows"][0]["key"] == "k-a"  # the fixture row left it out
    assert doc["token"] == "tok-123"


async def test_signed_webhook_without_a_secret_is_refused(ctx, monkeypatch):
    from grunt.webhook.incoming_service import IncomingWebhookService

    service = IncomingWebhookService()

    async def load(slug):
        return {"name": "w", "slug": slug, "is_enabled": True, "signature_type": "hmac_sha256",
                "secret": "", "action": "log_only"}  # fmt: skip

    monkeypatch.setattr(service, "_load_webhook", load)

    result = await service.receive("hook", b"{}", {})

    assert result == {"accepted": False, "detail": "Webhook has no secret configured"}
