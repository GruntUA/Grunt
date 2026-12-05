"""Access to contacts and addresses follows the documents they are linked to (#415).

``access_from: [["links", "link_doctype", "link_name"]]`` with
``access_from_write``: a user who may read one of the linked documents reads
the record, one who may write it changes and deletes the record, and a save
may link (or unlink) only documents the user may write. A record linked to
nothing is its owner's.
"""

import pytest
from fastapi import HTTPException

from tests.support import make_user

pytestmark = pytest.mark.asyncio

READER = "Ac Reader"
WRITER = "Ac Writer"

PARTY_DT = {
    "name": "AcParty",
    "label": "Ac Party",
    "module": "core",
    "title_field": "title",
    "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True}],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
        {"role": READER, "actions": ["read"]},
        {"role": WRITER, "actions": ["read", "write"]},
    ],
}
# Nobody but System Manager reads it.
SECRET_DT = {
    **PARTY_DT,
    "name": "AcSecret",
    "label": "Ac Secret",
    "permissions": [PARTY_DT["permissions"][0]],
}


@pytest.fixture
async def docs(ctx):
    from grunt.api.v1.meta import save_doctype

    for data in (PARTY_DT, SECRET_DT):
        await save_doctype(doctype_data={**data, "__is_new": True})
    await ctx.new_doc("Country", {"code": "UA", "title": "Ukraine", "title_uk": "Україна"})
    await ctx.db._session().commit()


@pytest.fixture
def as_user(ctx, db_session, engine):
    def enter(email: str, *roles: str):
        return ctx.context(db_session, engine, make_user(email, list(roles)))

    return enter


async def _doc(ctx, doctype: str, title: str) -> str:
    return (await ctx.new_doc(doctype, {"title": title}))["name"]


def _links(*refs: tuple[str, str]) -> list[dict]:
    return [{"link_doctype": dt, "link_name": name} for dt, name in refs]


async def _contact(ctx, first: str, *refs: tuple[str, str]) -> str:
    doc = await ctx.new_doc("Contact", {"first_name": first, "links": _links(*refs)})
    return doc["name"]


async def _names(ctx, doctype: str) -> set[str]:
    return {r["name"] for r in await ctx.get_list(doctype, fields=["name"])}


async def _commit(ctx) -> None:
    await ctx.db._session().commit()


async def test_reads_contacts_of_readable_documents(ctx, docs, as_user):
    party, secret = await _doc(ctx, "AcParty", "A"), await _doc(ctx, "AcSecret", "S")
    mine = await _contact(ctx, "Свій", ("AcParty", party))
    hidden = await _contact(ctx, "Таємний", ("AcSecret", secret))
    both = await _contact(ctx, "Обидва", ("AcSecret", secret), ("AcParty", party))
    await _commit(ctx)

    async with as_user("reader@example.com", READER):
        assert await _names(ctx, "Contact") == {mine, both}
        assert (await ctx.get_doc("Contact", both))["first_name"] == "Обидва"
        with pytest.raises(HTTPException):
            await ctx.get_doc("Contact", hidden)
    async with as_user("nobody@example.com"):
        assert await _names(ctx, "Contact") == set()


async def test_unlinked_record_is_its_owners(ctx, docs, as_user):
    async with as_user("owner@example.com"):
        own = await _contact(ctx, "Власний")
        await _commit(ctx)
        assert await _names(ctx, "Contact") == {own}
        await ctx.save_doc("Contact", own, {"position": "Директор"})
    async with as_user("other@example.com", READER):
        assert own not in await _names(ctx, "Contact")


async def test_writes_through_a_writable_document(ctx, docs, as_user):
    party = await _doc(ctx, "AcParty", "A")
    c = await _contact(ctx, "Іван", ("AcParty", party))
    await _commit(ctx)

    async with as_user("reader@example.com", READER):
        with pytest.raises(HTTPException):
            await ctx.save_doc("Contact", c, {"position": "Бухгалтер"})
    async with as_user("writer@example.com", WRITER):
        await ctx.save_doc("Contact", c, {"position": "Бухгалтер"})
        await _commit(ctx)
        await ctx.delete_doc("Contact", c)


async def test_links_only_documents_the_user_may_write(ctx, docs, as_user):
    party, secret = await _doc(ctx, "AcParty", "A"), await _doc(ctx, "AcSecret", "S")
    shared = await _contact(ctx, "Спільний", ("AcParty", party), ("AcSecret", secret))
    await _commit(ctx)

    async with as_user("reader@example.com", READER):
        with pytest.raises(HTTPException):  # reads the document, may not link to it
            await _contact(ctx, "Новий", ("AcParty", party))
    async with as_user("writer@example.com", WRITER):
        created = await _contact(ctx, "Новий", ("AcParty", party))
        with pytest.raises(HTTPException):  # adding a document it can't write
            await ctx.save_doc(
                "Contact", created, {"links": _links(("AcParty", party), ("AcSecret", secret))}
            )
        with pytest.raises(HTTPException):  # dropping one
            await ctx.save_doc("Contact", shared, {"links": _links(("AcParty", party))})
        # Its own links unchanged - other fields may change.
        await ctx.save_doc("Contact", shared, {"position": "Юрист"})


async def test_address_follows_contact_without_looping(ctx, docs, as_user):
    party = await _doc(ctx, "AcParty", "A")
    c = await _contact(ctx, "Іван", ("AcParty", party))
    # An address of the contact, and the contact linked back to it.
    address = await ctx.new_doc(
        "Address",
        {"country": "UA", "city_text": "Київ", "links": _links(("Contact", c))},
    )
    await ctx.save_doc(
        "Contact", c, {"links": _links(("AcParty", party), ("Address", address["name"]))}
    )
    await _commit(ctx)

    async with as_user("reader@example.com", READER):
        assert await _names(ctx, "Address") == {address["name"]}
        assert await _names(ctx, "Contact") == {c}
    async with as_user("nobody@example.com"):
        assert await _names(ctx, "Address") == set()


async def test_access_inspector_names_the_linked_document(ctx, docs, as_user):
    from grunt.metadata.registry import doctype_registry
    from grunt.permissions.explain import explain

    party, secret = await _doc(ctx, "AcParty", "A"), await _doc(ctx, "AcSecret", "S")
    c = await _contact(ctx, "Іван", ("AcParty", party), ("AcSecret", secret))
    await _commit(ctx)
    meta = await doctype_registry.get_meta("Contact")

    async with as_user("writer@example.com", WRITER):
        doc = await ctx.db.get_doc("Contact", c)
        for action in ("read", "write"):
            trace = await explain("writer@example.com", meta, action, doc)
            assert trace["allowed"]
            assert {(f["doctype"], f["allowed"]) for f in trace["followed"]} == {
                ("AcParty", True),
                ("AcSecret", False),
            }
