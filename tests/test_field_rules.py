"""Field validation rules beyond required (#321): minimum length, date range
(ISO or relative to today) and a message of the field's own in place of the
default ones."""

from datetime import date, timedelta

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from grunt.metadata.field import DocField
from grunt.utils.dates import local_today

pytestmark = pytest.mark.asyncio

RULES_DT = {
    "name": "RuleItem",
    "label": "Rule Item",
    "module": "core",
    "fields": [
        {
            "fieldname": "code",
            "label": "Code",
            "fieldtype": "Data",
            "min_length": 3,
            "max_length": 8,
        },
        {"fieldname": "born", "label": "Born", "fieldtype": "Date", "max_date": "today"},
        {
            "fieldname": "starts",
            "label": "Starts",
            "fieldtype": "Date",
            "min_date": "2026-01-01",
            "max_date": "today+30",
        },
        {
            "fieldname": "edrpou",
            "label": "EDRPOU",
            "fieldtype": "Data",
            "regex": r"^\d{8}$",
            "min_length": 8,
            "validation_message": "EDRPOU is 8 digits",
        },
        {
            "fieldname": "mail",
            "label": "Mail",
            "fieldtype": "Data",
            "validator": "email",
            "validation_message": "Work email please",
        },
    ],
}


@pytest.fixture
async def rules(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**RULES_DT, "__is_new": True})
    await ctx.db._session().commit()


async def _refused(ctx, data: dict) -> list[str]:
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("RuleItem", data)
    assert exc.value.status_code == 422
    detail = exc.value.detail
    assert isinstance(detail, list)
    return detail


async def test_min_length(ctx, rules):
    [error] = await _refused(ctx, {"code": "ab"})
    assert error.startswith("code: ") and "3" in error
    assert (await ctx.new_doc("RuleItem", {"code": "abc"}))["code"] == "abc"


async def test_relative_max_date(ctx, rules):
    tomorrow = local_today() + timedelta(days=1)
    [error] = await _refused(ctx, {"born": tomorrow.isoformat()})
    assert error.startswith("born: ") and local_today().strftime("%d.%m.%Y") in error
    assert await ctx.new_doc("RuleItem", {"born": local_today().isoformat()})


async def test_iso_min_date(ctx, rules):
    [error] = await _refused(ctx, {"starts": "2025-12-31"})
    assert error.startswith("starts: ") and "01.01.2026" in error
    assert await ctx.new_doc("RuleItem", {"starts": date(2026, 1, 1).isoformat()})


async def test_own_message_replaces_rule_messages(ctx, rules):
    assert await _refused(ctx, {"edrpou": "12ab"}) == ["edrpou: EDRPOU is 8 digits"]
    assert (await ctx.new_doc("RuleItem", {"edrpou": "12345678"}))["edrpou"] == "12345678"


async def test_own_message_replaces_validator_message(ctx, rules):
    from grunt.document.validators import register_validator
    from grunt.validators.email import EmailValidator

    register_validator(EmailValidator)
    assert await _refused(ctx, {"mail": "not-an-email"}) == ["mail: Work email please"]


async def test_empty_value_is_not_checked(ctx, rules):
    assert await ctx.new_doc("RuleItem", {"code": "", "born": None})


async def test_date_bound_must_be_a_date_or_relative():
    assert DocField(fieldname="d", fieldtype="Date", min_date=" today-7 ").min_date == "today-7"
    assert DocField(fieldname="d", fieldtype="Date", max_date="").max_date is None
    assert DocField(fieldname="d", fieldtype="Date", min_date="2026-1-5").min_date == "2026-01-05"
    with pytest.raises(ValidationError):
        DocField(fieldname="d", fieldtype="Date", min_date="2026-13-45")
    with pytest.raises(ValidationError):
        DocField(fieldname="d", fieldtype="Date", max_date="yesterday")
