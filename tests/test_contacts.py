"""Contacts and addresses linked to several documents (#336).

Covers the ``Contact`` controller (full name, one primary email/phone), the
``LinkedDocument`` rules (first link is primary, one primary per document),
the linked document's connections panel, rename/merge of a linked document,
its delete (link rows go, unlinked records go too) and the per-country
address template.
"""

import pytest
from fastapi import HTTPException

from grunt.contacts.links import linked_docs
from grunt.document.connections import get_connections
from grunt.geo.address_format import builtin_template, render_lines
from grunt.i18n.service import use_language

pytestmark = pytest.mark.asyncio

# The linked document lists its contacts in the connections panel.
CONTACTS_LINK = {
    "link_doctype": "Contact",
    "link_fieldname": "link_name",
    "parent_doctype": "LinkedDocument",
    "table_fieldname": "links",
}

PARTY_DT = {
    "name": "CtParty",
    "label": "Ct Party",
    "module": "core",
    "title_field": "title",
    "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True}],
    "links": [CONTACTS_LINK],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
        {"role": "Ct Reader", "actions": ["read"]},
    ],
}

OTHER_DT = {**PARTY_DT, "name": "CtOther", "label": "Ct Other"}


@pytest.fixture
async def party(ctx):
    from grunt.api.v1.meta import save_doctype

    for data in (PARTY_DT, OTHER_DT):
        await save_doctype(doctype_data={**data, "__is_new": True})
    await ctx.db._session().commit()


async def _party(ctx, title: str, doctype: str = "CtParty", **extra) -> str:
    return (await ctx.new_doc(doctype, {"title": title, **extra}))["name"]


async def _contact(ctx, first: str, *parties: str, doctype: str = "CtParty", **extra) -> str:
    rows = [{"link_doctype": doctype, "link_name": p} for p in parties]
    doc = await ctx.new_doc("Contact", {"first_name": first, "links": rows, **extra})
    return doc["name"]


async def _commit(ctx) -> None:
    await ctx.db._session().commit()


def _primary_for(doc, party: str) -> bool:
    return any(r["link_name"] == party and r["is_primary"] for r in doc["links"])


def _rows(doc) -> list[dict]:
    keep = ("link_doctype", "link_name", "is_primary")
    return [{k: r[k] for k in keep} for r in doc["links"]]


# Contact


async def test_contact_full_name_and_primary_values(ctx):
    doc = await ctx.new_doc(
        "Contact",
        {
            "last_name": "Шевченко",
            "first_name": "Тарас",
            "middle_name": "Григорович",
            "email_ids": [{"email": "a@example.com"}, {"email": "b@example.com"}],
            "phone_nos": [
                {"phone": "+380 44 000 00 00", "kind": "Work"},
                {"phone": "+380 67 000 00 00", "is_primary": True},
            ],
        },
    )
    assert doc["full_name"] == "Шевченко Тарас Григорович"
    # No row marked: the first becomes primary; a marked row wins.
    assert doc["email"] == "a@example.com"
    assert doc["phone"] == "+380 67 000 00 00"
    assert [r["is_primary"] for r in doc["email_ids"]] == [True, False]
    assert [r["is_primary"] for r in doc["phone_nos"]] == [False, True]


async def test_contact_rejects_bad_email(ctx):
    from grunt.startup.validators import load_validators

    load_validators()  # the app does it at startup
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("Contact", {"first_name": "X", "email_ids": [{"email": "nope"}]})
    assert exc.value.status_code == 422
    assert "email_ids" in str(exc.value.detail)


# Primary per document


async def test_first_linked_contact_is_primary_and_only_one(ctx, party):
    p = await _party(ctx, "Acme")
    first = await _contact(ctx, "Перший", p)
    second = await _contact(ctx, "Другий", p)
    await _commit(ctx)

    assert _primary_for(await ctx.get_doc("Contact", first), p)
    assert not _primary_for(await ctx.get_doc("Contact", second), p)

    # Ticking "Primary" in the links table of another contact moves the flag.
    rows = _rows(await ctx.get_doc("Contact", second))
    rows[0]["is_primary"] = True
    await ctx.save_doc("Contact", second, {"links": rows})
    await _commit(ctx)
    assert _primary_for(await ctx.get_doc("Contact", second), p)
    assert not _primary_for(await ctx.get_doc("Contact", first), p)


async def test_primary_is_per_document(ctx, party):
    a, b = await _party(ctx, "A"), await _party(ctx, "B")
    shared = await _contact(ctx, "Спільний", a)
    own_b = await _contact(ctx, "Свій", b)
    rows = _rows(await ctx.get_doc("Contact", shared))
    await ctx.save_doc(
        "Contact", shared, {"links": [*rows, {"link_doctype": "CtParty", "link_name": b}]}
    )
    await _commit(ctx)

    doc = await ctx.get_doc("Contact", shared)
    assert _primary_for(doc, a)
    assert not _primary_for(doc, b)  # B already had its primary contact
    assert _primary_for(await ctx.get_doc("Contact", own_b), b)


# The linked document's connections panel


async def test_connections_list_contacts_of_this_doctype_only(ctx, party):
    p = await _party(ctx, "Acme", name="same-name")
    other = await _party(ctx, "Інший", doctype="CtOther", name="same-name")
    ivan = await _contact(ctx, "Іван", p)
    await _contact(ctx, "Чужий", other, doctype="CtOther")
    await _commit(ctx)

    result = await get_connections("CtParty", p)
    (link,) = result["groups"][0]["links"]
    assert link["link_doctype"] == "Contact" and link["via_child"] is True
    # Same name, another DocType: not this document's contact.
    assert link["count"] == 1
    assert link["preview"] == [{"name": ivan, "title": "Іван"}]
    assert link["names"] == [ivan]
    # "+ New" opens a contact already linked here.
    assert link["preset"] == {"links": [{"link_name": p, "link_doctype": "CtParty"}]}


async def test_connections_skip_addresses(ctx, party, ukraine, db_session, engine):
    from tests.support import make_user

    p = await _party(ctx, "Acme")
    ivan = await _contact(ctx, "Іван", p)
    # An address of the same document: LinkedDocument rows too, not contacts.
    await ctx.new_doc(
        "Address",
        {
            "country": "UA",
            "city_text": "Київ",
            "street": "Main",
            "links": [{"link_doctype": "CtParty", "link_name": p}],
        },
    )
    await _commit(ctx)

    (link,) = (await get_connections("CtParty", p))["groups"][0]["links"]
    assert link["count"] == 1 and link["names"] == [ivan]

    # Reads the document: reads its contacts too (#415).
    async with ctx.context(db_session, engine, make_user("reader@example.com", ["Ct Reader"])):
        (link,) = (await get_connections("CtParty", p))["groups"][0]["links"]
        assert link["count"] == 1 and link["names"] == [ivan]


async def test_linked_docs_primary_first(ctx, party):
    p = await _party(ctx, "Acme")
    first = await _contact(ctx, "Перший", p)
    second = await _contact(ctx, "Другий", p)
    rows = _rows(await ctx.get_doc("Contact", second))
    rows[0]["is_primary"] = True
    await ctx.save_doc("Contact", second, {"links": rows})
    await _commit(ctx)

    docs = await linked_docs("Contact", "CtParty", p)
    assert [(d["name"], d["is_primary"]) for d in docs] == [(second, True), (first, False)]


# Rename / merge / delete of the linked document


async def test_rename_repoints_links(ctx, party):
    p = await _party(ctx, "Old")
    c = await _contact(ctx, "Іван", p)
    await _commit(ctx)

    await ctx.rename_doc("CtParty", p, "renamed-party")
    await _commit(ctx)

    rows = (await ctx.get_doc("Contact", c))["links"]
    assert [r["link_name"] for r in rows] == ["renamed-party"]


async def test_merge_does_not_duplicate_links(ctx, party):
    a, b = await _party(ctx, "A"), await _party(ctx, "B")
    both = await _contact(ctx, "Обидва", a, b)
    only_a = await _contact(ctx, "Лише А", a)
    await _commit(ctx)

    await ctx.delete_doc("CtParty", a, b)
    await _commit(ctx)

    assert [r["link_name"] for r in (await ctx.get_doc("Contact", both))["links"]] == [b]
    assert [r["link_name"] for r in (await ctx.get_doc("Contact", only_a))["links"]] == [b]


async def test_merge_keeps_one_primary(ctx, party):
    a, b = await _party(ctx, "A"), await _party(ctx, "B")
    of_a = await _contact(ctx, "Від А", a)
    of_b = await _contact(ctx, "Від Б", b)
    await _commit(ctx)

    await ctx.delete_doc("CtParty", a, b)
    await _commit(ctx)

    assert _primary_for(await ctx.get_doc("Contact", of_b), b)
    assert not _primary_for(await ctx.get_doc("Contact", of_a), b)


async def test_merge_moves_primary_of_a_dropped_duplicate(ctx, party):
    a, b = await _party(ctx, "A"), await _party(ctx, "B")
    gone = await _contact(ctx, "Тимчасовий", b)
    both = await _contact(ctx, "Обидва", a, b)  # primary for A, not for B
    await ctx.delete_doc("Contact", gone)  # B is left without a primary
    await _commit(ctx)

    await ctx.delete_doc("CtParty", a, b)
    await _commit(ctx)

    assert _rows(await ctx.get_doc("Contact", both)) == [
        {"link_doctype": "CtParty", "link_name": b, "is_primary": True}
    ]


async def test_merge_keeps_primary_of_the_target(ctx, party):
    a, b = await _party(ctx, "A"), await _party(ctx, "B")
    of_b = await _contact(ctx, "Від Б", b)
    both = await _contact(ctx, "Обидва", a, b)
    await _commit(ctx)

    await ctx.delete_doc("CtParty", a, b)
    await _commit(ctx)

    assert _primary_for(await ctx.get_doc("Contact", of_b), b)
    assert not _primary_for(await ctx.get_doc("Contact", both), b)


async def test_delete_drops_links_and_unlinked_records(ctx, party):
    a, b = await _party(ctx, "A"), await _party(ctx, "B")
    shared = await _contact(ctx, "Спільний", a, b)
    lonely = await _contact(ctx, "Самотній", a)
    await _commit(ctx)

    await ctx.delete_doc("CtParty", a)
    await _commit(ctx)

    assert [r["link_name"] for r in (await ctx.get_doc("Contact", shared))["links"]] == [b]
    with pytest.raises(HTTPException):
        await ctx.get_doc("Contact", lonely)


async def test_bulk_delete_drops_links(ctx, party):
    a = await _party(ctx, "A")
    c = await _contact(ctx, "Іван", a)
    await _commit(ctx)

    await ctx.bulk_delete_docs("CtParty", [a])
    await _commit(ctx)

    with pytest.raises(HTTPException):
        await ctx.get_doc("Contact", c)


# Address


@pytest.fixture
async def ukraine(ctx):
    await ctx.new_doc("Country", {"code": "UA", "title": "Ukraine", "title_uk": "Україна"})
    await ctx.new_doc("Country", {"code": "PL", "title": "Poland", "title_uk": "Польща"})
    await _commit(ctx)


async def test_address_uses_ukrainian_template(ctx, ukraine):
    region = await ctx.new_doc(
        "Region", {"title": "Kyiv Oblast", "title_uk": "Київська область", "country": "UA"}
    )
    with use_language("uk"):
        doc = await ctx.new_doc(
            "Address",
            {
                "country": "UA",
                "region": region["name"],
                "city_text": "Біла Церква",
                "street": "вул. Хрещатик",
                "building": "1",
                "zip_code": "01001",
            },
        )
    # No apartment: its separator disappears; directory names in Ukrainian.
    assert doc["full_address"] == (
        "вул. Хрещатик, 1, Біла Церква, Київська область, 01001, Україна"
    )


async def test_country_template_overrides_builtin(ctx, ukraine):
    await ctx.save_doc(
        "Country", "PL", {"address_template": "{{ city_title }} {{ zip_code }}\n{{ street }}"}
    )
    doc = await ctx.new_doc(
        "Address",
        {"country": "PL", "city_text": "Kraków", "zip_code": "30-001", "street": "Floriańska"},
    )
    assert doc["full_address"] == "Kraków 30-001, Floriańska"


async def test_country_rejects_broken_template(ctx, ukraine):
    with pytest.raises(HTTPException) as exc:
        await ctx.save_doc("Country", "PL", {"address_template": "{% if %}"})
    assert exc.value.status_code == 422


async def test_render_lines_drops_empty_parts():
    lines = render_lines(
        builtin_template("ZZ"),  # no template of its own: the default
        {
            "street": "Main St",
            "building": "5",
            "apartment": "",
            "zip_code": "",
            "city_title": "Springfield",
            "region_title": "",
            "country_title": "USA",
        },
    )
    assert lines == ["Main St 5", "Springfield", "USA"]
