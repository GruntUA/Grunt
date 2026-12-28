"""Source-string extractor."""

import json

from grunt.i18n.extract import extract_all


def test_extracts_python_calls(tmp_path):
    pkg = tmp_path / "apps" / "grunt" / "grunt"
    pkg.mkdir(parents=True)
    (pkg / "x.py").write_text(
        "from grunt.i18n import _, pgettext, ngettext\n"
        '_("Hello")\n'
        'pgettext("button", "Save")\n'
        'ngettext("%(n)d item", "%(n)d items", n)\n',
    )
    keyed = {(r["source"], r["context"]): r for r in extract_all(tmp_path)}

    assert keyed[("Hello", "")]["origin"] == "grunt"
    assert ("Save", "button") in keyed
    # ngettext -> one plural entry, keyed by the singular msgid
    assert keyed[("%(n)d item", "")]["plural_source"] == "%(n)d items"
    assert ("%(n)d items", "") not in keyed


def test_extracts_ts_and_context_pipe(tmp_path):
    fe = tmp_path / "apps" / "grunt" / "frontend" / "src"
    fe.mkdir(parents=True)
    (fe / "C.vue").write_text(
        "<template>{{ t('World') }} {{ $t('meta:Widget.note|Нотатка') }}</template>",
    )
    keyed = {(r["source"], r["context"]) for r in extract_all(tmp_path)}

    assert ("World", "") in keyed
    assert ("Нотатка", "meta:Widget.note") in keyed


def test_extracts_doctype_json(tmp_path):
    dt_dir = tmp_path / "apps" / "myapp" / "myapp" / "doctypes" / "Foo"
    dt_dir.mkdir(parents=True)
    (dt_dir / "Foo.json").write_text(
        json.dumps(
            {
                "name": "Foo",
                "label": "Фу",
                "description": "Опис типу",
                "fields": [
                    {
                        "fieldname": "s",
                        "label": "Стан",
                        "description": "Поточний стан",
                        "placeholder": "Оберіть…",
                        "fieldtype": "Select",
                        "options": "Новий|Star\nСтарий",
                        "translatable": True,
                    },
                    {"fieldname": "c", "fieldtype": "Select", "options": "Код"},
                ],
                "status_indicators": [{"value": "Новий", "label": "Новий"}],
            }
        ),
    )
    rows = extract_all(tmp_path)
    keyed = {(r["source"], r["context"]) for r in rows}

    assert ("Фу", "meta:Foo") in keyed
    assert ("Опис типу", "help:Foo") in keyed
    assert ("Стан", "meta:Foo.s") in keyed
    assert ("Поточний стан", "help:Foo.s") in keyed  # description -> help:
    assert ("Оберіть…", "hint:Foo.s") in keyed  # placeholder -> hint:
    assert ("Новий", "select:Foo.s") in keyed  # icon suffix dropped
    assert not any(ctx == "select:Foo.c" for _, ctx in keyed)  # not translatable
    assert ("Новий", "status:Foo") in keyed
    assert all(r["origin"] == "myapp" for r in rows)


def test_skips_numbers_and_codes(tmp_path):
    dt_dir = tmp_path / "apps" / "grunt" / "grunt" / "doctypes" / "W"
    dt_dir.mkdir(parents=True)
    (dt_dir / "W.json").write_text(
        json.dumps(
            {
                "name": "W",
                "label": "Віджет",
                "fields": [
                    {
                        "fieldname": "period",
                        "label": "Період",
                        "fieldtype": "Select",
                        "options": "30d\n90d\n365d",
                        "translatable": True,
                    },
                    {
                        "fieldname": "coef",
                        "label": "Коеф.",
                        "fieldtype": "Select",
                        "options": "1.5\n2.0\n10",
                        "translatable": True,
                    },
                    {
                        "fieldname": "age",
                        "label": "Вік",
                        "fieldtype": "Select",
                        "options": "3 months\n30 days",
                        "translatable": True,
                    },
                ],
            }
        ),
    )
    sources = {r["source"] for r in extract_all(tmp_path)}

    assert "Віджет" in sources and "Період" in sources  # labels kept
    assert "3 months" in sources and "30 days" in sources  # real phrases kept
    for junk in ("30d", "90d", "365d", "1.5", "2.0", "10"):
        assert junk not in sources


def test_skips_vendor_and_test_dirs(tmp_path):
    pkg = tmp_path / "apps" / "grunt" / "grunt"
    (pkg / "node_modules").mkdir(parents=True)
    (pkg / "node_modules" / "junk.py").write_text('_("nope")')
    (pkg / "tests").mkdir(parents=True)
    (pkg / "tests" / "test_x.py").write_text('_("also nope")')
    keyed = {(r["source"], r["context"]) for r in extract_all(tmp_path)}

    assert ("nope", "") not in keyed
    assert ("also nope", "") not in keyed


def test_extracts_translatable_texts_of_standard_records(tmp_path):
    def write(path, data):
        path.mkdir(parents=True)
        (path / f"{path.name}.json").write_text(json.dumps(data))

    doctypes = tmp_path / "apps" / "grunt" / "grunt" / "site" / "doctypes"
    write(
        doctypes / "Checklist",
        {
            "name": "Checklist",
            "fields": [
                {"fieldname": "title", "fieldtype": "Data", "translatable": True},
                {"fieldname": "code", "fieldtype": "Data"},
                {"fieldname": "steps", "fieldtype": "Table", "options": "Step"},
            ],
        },
    )
    write(
        doctypes / "Step",
        {
            "name": "Step",
            "fields": [{"fieldname": "title", "fieldtype": "Data", "translatable": True}],
        },
    )
    write(
        tmp_path / "apps" / "myapp" / "myapp" / "records" / "checklist" / "setup",
        {
            "doctype": "Checklist",
            "name": "setup",
            "title": "Get started",
            "code": "not-a-label",
            "steps": [{"doctype": "Step", "title": "Add a user"}],
        },
    )

    keyed = {(r["source"], r["context"]): r for r in extract_all(tmp_path)}
    assert keyed[("Get started", "record:Checklist.title")]["origin"] == "myapp"
    assert ("Add a user", "record:Step.title") in keyed
    assert not any(source == "not-a-label" for source, _ in keyed)


def test_extracts_labels_of_field_appearances(tmp_path):
    dots = tmp_path / "apps" / "demo" / "field_appearances" / "dots"
    dots.mkdir(parents=True)
    (dots / "manifest.json").write_text(json.dumps({"label": "Dots", "types": ["Rating"]}))
    other = tmp_path / "apps" / "demo" / "other" / "dots"
    other.mkdir(parents=True)
    (other / "manifest.json").write_text(json.dumps({"label": "Not a label"}))
    keyed = {(r["source"], r["context"]): r for r in extract_all(tmp_path)}

    assert keyed[("Dots", "")]["origin"] == "demo"
    assert ("Not a label", "") not in keyed
