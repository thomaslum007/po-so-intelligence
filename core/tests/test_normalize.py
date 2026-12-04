from datetime import date
from decimal import Decimal

import pytest

from po_core import issue_codes as ic
from po_core.normalize import (
    NumberFormat,
    compose_sku,
    lookup,
    parse_date,
    parse_date_or_term,
    parse_number,
    transform_code,
)
from po_core.profiles.model import CodeTransform, DictEntry

# --- numbers (§11.3) -----------------------------------------------------------------------------

EN = NumberFormat(decimal_separator=".", thousands_separator=",", strip_symbols=("$",))
EU = NumberFormat(decimal_separator=",", thousands_separator=".")
NONE = NumberFormat()


@pytest.mark.parametrize(("raw", "fmt", "expected"), [
    ("1,000", EN, Decimal("1000")),
    ("10,200", EN, Decimal("10200")),
    ("1000", EN, Decimal("1000")),
    ("$0.000", EN, Decimal("0.000")),
    ("6.000", EN, Decimal("6.000")),
    ("1.234.567,5", EU, Decimal("1234567.5")),
    ("6.000", EU, Decimal("6000")),
    ("-12.5", EN, Decimal("-12.5")),
    ("(12.5)", EN, Decimal("-12.5")),
    ("  42 ", NONE, Decimal("42")),
])
def test_parse_number(raw, fmt, expected):
    out = parse_number(raw, fmt)
    assert out.ok, out.problems
    assert out.value == expected
    assert isinstance(out.value, Decimal)


@pytest.mark.parametrize(("raw", "fmt", "code"), [
    ("6.000", NONE, ic.NUMBER_AMBIGUOUS),  # §11.3: ambiguous without a convention
    ("1,000", NONE, ic.NUMBER_AMBIGUOUS),
    ("1,00", EN, ic.NUMBER_PARSE_ERROR),  # bad grouping
    ("1.000,5", EN, ic.NUMBER_PARSE_ERROR),  # wrong convention
    ("12a", EN, ic.NUMBER_PARSE_ERROR),
])
def test_number_problems(raw, fmt, code):
    out = parse_number(raw, fmt)
    assert out.value is None
    assert out.problems[0].code == code


def test_empty_number_is_missing_not_error():
    out = parse_number("  ", EN)
    assert out.value is None and not out.problems


def test_strip_insignificant():
    fmt = NumberFormat(".", ",", strip_insignificant=True)
    assert str(parse_number("6.000", fmt).value) == "6"
    assert str(parse_number("6.50", fmt).value) == "6.5"


# --- dates (§11.1) -------------------------------------------------------------------------------

@pytest.mark.parametrize(("raw", "formats", "yy", "expected"), [
    ("03/04/2027", ["DD/MM/YYYY"], None, date(2027, 4, 3)),
    ("03/04/2027", ["MM/DD/YYYY"], None, date(2027, 3, 4)),
    ("16-Apr-26", ["DD-Mon-YY"], "20YY", date(2026, 4, 16)),
    ("16-APR-26", ["DD-Mon-YY"], "20YY", date(2026, 4, 16)),
    ("16.04.2026", ["DD.MM.YYYY"], None, date(2026, 4, 16)),
    ("13/04/2027", ["DD/MM/YYYY", "MM/DD/YYYY"], None, date(2027, 4, 13)),  # only one reading is valid
    ("16 April 2026", ["D Month YYYY"], None, date(2026, 4, 16)),
])
def test_parse_date(raw, formats, yy, expected):
    out = parse_date(raw, formats, yy)
    assert out.ok, out.problems
    assert out.value == expected


@pytest.mark.parametrize(("raw", "formats", "yy", "code"), [
    ("03-04-27", ["DD/MM/YYYY"], None, ic.DATE_UNPARSEABLE),  # §11.1: not configured -> review
    ("03/04/2027", ["DD/MM/YYYY", "MM/DD/YYYY"], None, ic.DATE_AMBIGUOUS),  # never swap silently
    ("31/02/2027", ["DD/MM/YYYY"], None, ic.DATE_INVALID),
    ("16-Apr-26", ["DD-Mon-YY"], None, ic.DATE_TWO_DIGIT_YEAR_POLICY_MISSING),
    ("16-Xyz-26", ["DD-Mon-YY"], "20YY", ic.DATE_INVALID),
    ("16-Apr-26", [], "20YY", ic.DATE_FORMAT_NOT_CONFIGURED),
])
def test_date_problems(raw, formats, yy, code):
    out = parse_date(raw, formats, yy)
    assert out.value is None
    assert out.problems[0].code == code


def test_ambiguous_date_lists_candidates():
    out = parse_date("03/04/2027", ["DD/MM/YYYY", "MM/DD/YYYY"], None)
    assert set(out.problems[0].data["candidates"].values()) == {"2027-04-03", "2027-03-04"}


# --- delivery terms (§11.2) ----------------------------------------------------------------------

def test_delivery_term_not_a_date():
    out = parse_date_or_term("Shortest Delivery Time", ["DD-Mon-YY"], "20YY",
                             {"Shortest Delivery Time": "ASAP"})
    assert out.value.date is None
    assert out.value.term == "Shortest Delivery Time"
    assert out.value.term_code == "ASAP"
    assert out.problems[0].code == ic.DELIVERY_NOT_A_DATE


def test_delivery_date_parses_as_date():
    out = parse_date_or_term("30-May-26", ["DD-Mon-YY"], "20YY")
    assert out.ok and out.value.date == date(2026, 5, 30)


def test_date_like_delivery_that_fails_is_a_date_problem_not_a_term():
    out = parse_date_or_term("03/04/2027", ["DD-Mon-YY"], "20YY")
    assert out.value is None
    assert out.problems[0].code == ic.DATE_UNPARSEABLE


@pytest.mark.parametrize("raw", ["ASAP", "TBA", "As per schedule"])
def test_common_terms(raw):
    out = parse_date_or_term(raw, ["DD/MM/YYYY"], None)
    assert out.value.term == raw and out.problems[0].code == ic.DELIVERY_NOT_A_DATE


# --- dictionaries (§11.4) ------------------------------------------------------------------------

def test_dictionary_case_insensitive_and_whitespace():
    out = lookup("  Blue ", {"blue": "BLUE"}, dictionary="colour")
    assert out.ok and out.value == "BLUE"


def test_dictionary_case_sensitive():
    assert lookup("Blue", {"blue": "BLUE"}, case_sensitive=True, dictionary="colour").value is None


def test_unknown_value_flagged_not_passed_through():
    out = lookup("NVY", {"blue": "BLUE"}, dictionary="colour")
    assert out.value is None
    assert out.problems[0].code == ic.UNKNOWN_DICTIONARY_VALUE


def test_unconfirmed_entry_gives_value_and_problem():
    out = lookup("LL", {"LL": DictEntry(value="XL", confirmed=False, note="§27 #6")}, dictionary="size")
    assert out.value == "XL"
    assert out.problems[0].code == ic.DICTIONARY_ENTRY_UNCONFIRMED


# --- codes and SKU (§11.4, §14.2) ----------------------------------------------------------------

@pytest.mark.parametrize(("raw", "t", "expected"), [
    ("#2038", CodeTransform(strip_prefix=["#"]), "2038"),
    ("ng 1001", CodeTransform(remove_whitespace=True, case="upper"), "NG1001"),
    ("38", CodeTransform(zero_pad=6), "000038"),
    ("AB-1-X", CodeTransform(strip_suffix=["-X"]), "AB-1"),
])
def test_transform_code(raw, t, expected):
    assert transform_code(raw, t).value == expected


def test_compose_sku():
    out = compose_sku("{productCode}-{colour}-{size}", {"productCode": "2038", "colour": "BLUE", "size": "XS"})
    assert out.value == "2038-BLUE-XS"


def test_compose_sku_missing_component():
    out = compose_sku("{productCode}-{colour}-{size}", {"productCode": "2038", "colour": None, "size": "XS"})
    assert out.value is None and out.problems[0].code == ic.SKU_COMPONENT_MISSING
