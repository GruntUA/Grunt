"""ChangeSuggestion - a change an integration proposes for a document."""

import pytest

from grunt.errors import APIError

pytestmark = pytest.mark.asyncio


async def test_doctype_is_registered(ctx):
    meta = await ctx.get_meta("ChangeSuggestion")
    names = {f.fieldname for f in meta.doc.fields}
    assert {
        "ref_doctype",
        "ref_name",
        "kind",
        "fields",
        "current_value",
        "proposed_value",
        "source",
        "source_key",
        "note",
        "status",
        "resolved_by",
        "resolved_at",
    } <= names
    assert meta.doc.track_changes is False


async def test_update_requires_fields_and_document(ctx):
    with pytest.raises(APIError):
        await ctx.new_doc(
            "ChangeSuggestion",
            {"kind": "Update", "ref_doctype": "User", "ref_name": "x", "source": "idoc"},
        )
    with pytest.raises(APIError):
        await ctx.new_doc(
            "ChangeSuggestion",
            {"kind": "Update", "ref_doctype": "User", "fields": "full_name", "source": "idoc"},
        )


async def test_create_has_no_document(ctx):
    with pytest.raises(APIError):
        await ctx.new_doc(
            "ChangeSuggestion",
            {
                "kind": "Create",
                "ref_doctype": "User",
                "ref_name": "x",
                "source": "idoc",
                "source_key": "k",
            },
        )
    doc = await ctx.new_doc(
        "ChangeSuggestion",
        {
            "kind": "Create",
            "ref_doctype": "User",
            "source": "idoc",
            "source_key": "k",
            "proposed_value": {"full_name": "A"},
        },
    )
    assert doc["status"] == "Open"


async def test_open_status_reads_as_a_state_in_ukrainian(ctx):
    """ "Open" alone is the verb «Відкрити»; a suggestion's status is «Відкрита»."""
    from grunt.i18n.meta import translate_doctype_meta
    from grunt.metadata.registry import doctype_registry

    meta = await doctype_registry.get_meta("ChangeSuggestion")
    assert meta
    data = translate_doctype_meta(meta.doc.model_dump(), lang="uk")
    labels = {i["value"]: i["label"] for i in data["status_indicators"]}
    assert labels["Open"] == "Відкрита"
