"""Dashboard charts grouped by a record (a Link, owner/modified_by - a user id,
#357) show its title; records sharing a title must stay apart in the legend."""

import pytest

from grunt.metadata.registry import doctype_registry
from grunt.reports.widget_compute import _group_labels


@pytest.mark.asyncio
async def test_namesakes_get_distinct_labels(ctx):
    ids = []
    for key in ("ivan1", "ivan2"):
        doc = await ctx.new_doc(
            "User", {"email": f"{key}@example.com", "first_name": "Ivan", "last_name": "Test"}
        )
        ids.append(doc["name"])
    await ctx.db._session().commit()
    meta = await doctype_registry.get_meta("ToDo")

    labels = await _group_labels(meta, "owner", [*ids, None])

    assert labels[ids[0]] == "Test Ivan"
    assert labels[ids[1]] == f"Test Ivan ({ids[1]})"
    assert labels["None"] == "None"
    assert len(set(labels.values())) == 3
    # Not a record: values as they are.
    assert await _group_labels(meta, "status", ["Open", "Closed"]) == {
        "Open": "Open",
        "Closed": "Closed",
    }
