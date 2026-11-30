"""Cell parsing for DataImport (grunt.data_import.values) and CSV sniffing."""

from datetime import date, datetime

import pytest

from grunt.data_import.values import parse_date, parse_datetime, parse_number
from grunt.io.importers.csv import decode, sniff_delimiter


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1234", 1234.0),
        ("1 234,56", 1234.56),
        ("1 234,56", 1234.56),
        ("1,234.56", 1234.56),
        ("1.234,56", 1234.56),
        ("7,5", 7.5),
        ("-3.25", -3.25),
        ("12%", 12.0),
    ],
)
def test_parse_number(text, expected):
    assert parse_number(text) == expected


def test_parse_number_refuses_junk():
    with pytest.raises(ValueError):
        parse_number("abc")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("31.12.2025", date(2025, 12, 31)),
        ("1/2/2026", date(2026, 2, 1)),
        ("01.02.26", date(2026, 2, 1)),
        ("2025-12-31", date(2025, 12, 31)),
        ("2025-12-31 10:00:00", date(2025, 12, 31)),
    ],
)
def test_parse_date(text, expected):
    assert parse_date(text) == expected


def test_parse_date_refuses_impossible():
    with pytest.raises(ValueError):
        parse_date("32.13.2025")


def test_parse_datetime():
    assert parse_datetime("31.12.2025 09:30") == datetime(2025, 12, 31, 9, 30)
    assert parse_datetime("31.12.2025") == datetime(2025, 12, 31)
    assert parse_datetime("2025-12-31 09:30:15") == datetime(2025, 12, 31, 9, 30, 15)


def test_sniff_delimiter():
    assert sniff_delimiter("a;b;c\n1;2,5;3\n") == ";"
    assert sniff_delimiter("a,b\n1,2\n") == ","
    assert sniff_delimiter("a\tb\n1\t2\n") == "\t"
    assert sniff_delimiter("single\nvalue\n") == ","


def test_decode_falls_back_to_cp1251():
    assert decode("Назва".encode("cp1251")) == "Назва"
    assert decode("﻿Назва".encode()) == "Назва"
