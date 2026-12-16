# Contacts and addresses

A **Contact** (a person, with emails and phones) and an **Address** can belong
to several documents at once: the same director is the contact of a
counterparty and of a contract, the same office is the address of two
organisations. Each keeps one record instead of copies in every app.

## The records

**Contact**: last name, first name, middle name, position, organisation, notes,
and two tables:

- **Emails**: one or more addresses; one of them is primary.
- **Phones**: number and type (mobile, work, home, fax, other); one is primary.

When no row is marked, the first one becomes primary. The primary email and
phone are copied to the contact itself (`email`, `phone`) for the list,
search and filters. `full_name` is built from the name fields.

**Address**: country, region, city, postal code, street, building, apartment.
`full_address` is the whole address on one line, written by the country's
template (see below).

Both have a **Linked documents** table (`links`, rows of `LinkedDocument`):
document type, document, and **Primary**.

## Primary per document

"Primary" belongs to the link, not to the record: Ivan can be the primary
contact of counterparty A and an ordinary one of counterparty B.

- The first contact (address) linked to a document becomes its primary one.
- Marking another one primary clears the flag on the others of that document.

Contact and Address do it in their controllers. A DocType of your own with a
`LinkedDocument` table gets the same by calling the helpers:

```python
lazy from grunt.contacts.links import fill_primary, sync_primary


class Site(Document):
    async def validate(self) -> None:
        await fill_primary(self)

    async def after_save(self) -> None:
        await sync_primary(self)
```

## Linking

**On the contact or address**: its **Linked documents** table, a row per
document; tick **Primary** to make it the main one of that document.

**On the linked document**: declare the records in its DocType's **Document
links** table (DocType → Actions and links), and its form's connections panel
lists them, with a count, a preview, "view all" and **+** for a new one
already linked to this document:

```json
"links": [
  {"link_doctype": "Contact", "link_fieldname": "link_name",
   "parent_doctype": "LinkedDocument", "table_fieldname": "links", "group": "Contacts"},
  {"link_doctype": "Address", "link_fieldname": "link_name",
   "parent_doctype": "LinkedDocument", "table_fieldname": "links", "group": "Contacts"}
]
```

`link_name` is a DynamicLink, so the panel matches `link_doctype` too: a
document of another type with the same name is not counted. The panel shows
on the first tab of the form, or on the Tab with `show_connections`.

## Access

Contact and Address take their access from the documents they are linked to
(`"access_from": [["links", "link_doctype", "link_name"]]` with
`"access_from_write": true`):

- a user who may **read** one of the linked documents reads the record - in
  lists, the form, the connections panel, global search and print;
- a user who may **write** one of them changes and deletes the record;
- anyone may create a record, but a save may link it to - or unlink it from -
  only documents the user may write;
- a record linked to nothing is its owner's (`owner == user`);
- System Manager changes any record; it reads the ones linked to nothing and
  the ones of documents it reads (as everyone, a linked record follows its
  documents).

The same works for any DocType with a child table of references: name the
Table field and its doctype / id fields in `access_from`. A cycle (an address
linked to a contact linked back to that address) grants nothing through
itself. A site may still change these rules on the DocType form.

`"access_from_roles": ["System Manager"]` names the roles whose own rules
decide *every* record - followed or not (change suggestions use it: System
Manager sees all of them). Every other role then reads a record only through
what it points at; one pointing at nothing, or at a removed DocType, is not
theirs.

`"access_from_doctype": true` lets a record that names a DocType but no
document (a suggestion to create one, a note on the DocType as a whole)
follow that DocType: whoever may read some of its documents reads it.
Without it such a record points at nothing - a file uploaded from a new,
unsaved form stays its owner's.

`"access_from_fields": "fields"` names a column listing, comma-separated,
fields of the document a record is about (a change suggestion's `fields`).
A record naming a field the reader may not see there (`hidden_fields` of the
target's rules) is not readable through that document at all - not listed,
counted or opened, so not even the change itself is told. The roles of
`access_from_roles` keep reading by their own rules.

`"masked_fields": [...]` lists the fields an `after_read` hook masks row by
row (a suggestion's values and note, by the fields its target hides from the
reader - System Manager included). No role may filter, sort, group,
aggregate or search by them - that is a 403 (the search box skips them),
since which rows match would tell a masked value.

## Rename, merge, delete

- **Rename** of a linked document rewrites its links.
- **Delete with a replacement** moves the links to the replacement; a record
  linked to both keeps one link. When the replacement already has a primary
  contact (address), it stays the only one.
- **Delete** removes the links to the document. A contact or address left
  without any link is deleted with it.

## Address format per country

**Country → Address template** is a Jinja template of an address in that
country. Each line of the output is a line of the address. Empty lines and
stray commas are dropped, so a template can name every field without
`{% if %}` around each one:

```jinja
{{ street }}, {{ building }}, {{ apartment }}
{{ city_title }}
{{ region_title }}
{{ zip_code }}
{{ country_title }}
```

Variables: the Address fields (`street`, `building`, `apartment`, `zip_code`,
`city_text`, `address_type`, `country`, `region`, `city`) and `country_title`,
`region_title`, `city_title`: the names from the directory, in Ukrainian
when the reader's language is Ukrainian, else in English. `city_title` is
the typed city when there is one.

An empty template means the built-in one, a file in
`grunt/geo/templates/address/`: `<country code>.jinja` (`UA.jinja`, the
Ukrainian order above), else `default.jinja` ("street, postal code + city,
region, country").

## In print formats

A print format that mentions them gets the records linked to the printed
document, primary first:

- `addresses`, `primary_address`: each address has every field plus `display`,
  its lines joined by `<br>`;
- `contacts`, `primary_contact`.

```html
{% if primary_address %}<p>{{ primary_address.display }}</p>{% endif %}
{% if primary_contact %}
  <p>{{ primary_contact.full_name }}, {{ primary_contact.position }}<br>
     {{ primary_contact.phone }} · {{ primary_contact.email }}</p>
{% endif %}
```

They are only loaded for a template whose text contains `address` /
`contact` or that includes, extends or imports another template, and only the
records the user may read.
