"""The site's DocType against its files: difference, three-way merge, choosing changes."""

import pytest

from grunt.metadata.doctype import DocType
from grunt.metadata.layers import diff, merge, pick


def f(name: str, **attrs) -> dict:
    return {"fieldname": name, "label": name, "fieldtype": "Data", **attrs}


def _d(*fields: dict, **attrs) -> dict:
    data = {"name": "Box", "label": "Box", "module": "core", "fields": list(fields), **attrs}
    return DocType.model_validate(data).model_dump(mode="json")


def _names(definition: dict) -> list[str]:
    return [x["fieldname"] for x in definition["fields"]]


def test_diff_paths():
    base = _d(f("title"), f("old"), title_field="name")
    cur = _d(f("title", label="Topic"), f("phone"), title_field="title")
    assert {(c.path, c.kind) for c in diff(base, cur)} == {
        ("title_field", "changed"),
        ("fields.title.label", "changed"),
        ("fields.phone", "added"),
        ("fields.old", "removed"),
    }


def test_nothing_changed():
    assert diff(_d(f("a")), _d(f("a"))) == []


def test_bookkeeping_is_not_a_change():
    base = _d(f("a"), app="crm")
    cur = _d(f("a"), permissions_base=[{"role": "All", "actions": ["read"]}])
    assert diff(base, cur) == []


def test_reorder_is_one_change():
    assert [c.path for c in diff(_d(f("a"), f("b")), _d(f("b"), f("a")))] == ["field_order"]


def test_merge_keeps_site_and_takes_source():
    m = merge(_d(f("a")), _d(f("a", label="Site"), f("local")), _d(f("a", required=True), f("new")))
    a = m.definition["fields"][0]
    assert (a["label"], a["required"]) == ("Site", True)
    assert set(_names(m.definition)) == {"a", "local", "new"}
    assert m.conflicts == []


def test_merge_conflict_keeps_site():
    m = merge(_d(f("a", label="0")), _d(f("a", label="Site")), _d(f("a", label="App")))
    assert m.definition["fields"][0]["label"] == "Site"
    assert m.conflicts == ["fields.a.label"]


def test_merge_same_change_on_both_sides_is_no_conflict():
    m = merge(_d(f("a", label="0")), _d(f("a", label="X")), _d(f("a", label="X")))
    assert m.definition["fields"][0]["label"] == "X"
    assert m.conflicts == []


def test_merge_removed_fields():
    # removed by the app though edited here: gone, reported; removed here: stays removed
    m = merge(_d(f("a", label="0"), f("b")), _d(f("a", label="Site")), _d(f("b")))
    assert m.definition["fields"] == []
    assert m.conflicts == ["fields.a"]


def test_merge_field_added_on_both_sides():
    m = merge(_d(), _d(f("a", label="Site")), _d(f("a", label="App")))
    assert m.definition["fields"][0]["label"] == "Site"
    assert m.conflicts == ["fields.a.label"]


def test_merge_order():
    # the site didn't reorder: the source's order, a local field after its neighbour
    m = merge(_d(f("a"), f("b")), _d(f("a"), f("x"), f("b")), _d(f("b"), f("n"), f("a")))
    assert _names(m.definition) == ["b", "n", "a", "x"]
    # it did: the site's order, a new field after its neighbour in the source
    m = merge(_d(f("a"), f("b")), _d(f("b"), f("a")), _d(f("a"), f("n"), f("b")))
    assert _names(m.definition) == ["b", "a", "n"]


def test_merge_actions():
    base = _d(actions=[{"action": "one"}])
    site = _d(actions=[{"action": "one", "hidden": True}])
    source = _d(actions=[{"action": "one"}, {"action": "two"}])
    got = merge(base, site, source).definition["actions"]
    assert [(a["action"], a["hidden"]) for a in got] == [("one", True), ("two", False)]


def test_pick():
    base, cur = _d(f("a")), _d(f("a", label="Site"), f("b"), title_field="b")
    got = pick(base, cur, ["fields.b"])
    assert _names(got) == ["a", "b"]
    assert got["fields"][0]["label"] == "a"
    assert got["title_field"] == base["title_field"]


def test_pick_everything_is_the_current_definition():
    base = _d(f("a"), f("b"), f("c"))
    cur = _d(f("c"), f("x"), f("a", label="Site"), title_field="x")
    assert pick(base, cur, [c.path for c in diff(base, cur)]) == cur


def test_pick_unknown_path():
    with pytest.raises(ValueError, match="nope"):
        pick(_d(), _d(title_field="x"), ["nope"])


def test_empty_values_are_equal():
    # the form sends "" where the file has nothing
    base, cur = _d(f("a"), autoname=None), _d(f("a", options="", description=""), autoname="")
    assert diff(base, cur) == []
    assert merge(base, cur, _d(f("a", options="x"))).definition["fields"][0]["options"] == "x"


def test_ext_base_follows_its_attributes():
    ext = {"crm": {"required": False}}
    base = _d(f("a", required=True, ext_base=ext))
    cur = _d(f("a", required=False, label="Site"))  # the site took the attribute over
    assert [c.path for c in diff(base, cur)] == ["fields.a.label", "fields.a.required"]
    assert pick(base, cur, ["fields.a.label"])["fields"][0]["ext_base"] == ext
    assert pick(base, cur, ["fields.a.required"])["fields"][0]["ext_base"] is None
    m = merge(base, cur, base)
    assert m.definition["fields"][0]["ext_base"] is None and m.conflicts == []


def test_merge_index_over_a_removed_field():
    base = _d(f("a"), f("b"), f("c"))
    cur = _d(f("a"), f("b"), f("c"), indexes=[["a", "b"], ["a", "c"]], unique_together=[["b", "c"]])
    m = merge(base, cur, _d(f("a"), f("c")))
    assert m.definition["indexes"] == [["a", "c"]]
    assert m.definition["unique_together"] == []
    assert m.conflicts == ["indexes", "unique_together"]


def test_merge_settings_naming_a_removed_field():
    base = _d(f("a"), f("b"))
    cur = _d(f("a"), f("b"), sort_field="b", list_columns=["a", "b"], title_field="b")
    m = merge(base, cur, _d(f("a"), title_field="a"))
    d = m.definition
    assert (d["sort_field"], d["list_columns"], d["title_field"]) == (None, ["a"], "a")
    assert set(m.conflicts) == {"title_field", "sort_field", "list_columns"}
