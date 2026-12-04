"""Master data import (step 2.1). Synthetic data only (tests/fixtures/synthetic_master.py)."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "fixtures"))
import synthetic_master as sm

from po_core.masterdata import read_master
from po_core.uom.convert import Converter


def codes(res):
    return sorted({p.code for p in res.problems if p.level == "error"})


def with_rows(sheet: str, *rows, replace: bool = False) -> dict:
    s = {k: list(v) for k, v in sm.SHEETS.items()}
    s[sheet] = [s[sheet][0], *rows] if replace else [*s[sheet], *rows]
    return s


@pytest.fixture
def wb(tmp_path):
    def make(sheets=None):
        return read_master(sm.write_workbook(tmp_path / "m.xlsx", sheets))
    return make


def test_synthetic_workbook_imports(wb):
    res = wb()
    assert res.ok, res.problems
    m = res.master
    assert res.counts == {"uoms": 8, "products": 3, "variants": 8, "pack_levels": 4}
    assert m.registry.base_uom_by_category == {"count": "PCS", "weight": "KG"}
    assert m.variants["2038-BLUE-XS"].sellable_uoms == ["BOX100", "CTN"]
    assert m.pack_levels[1].factor == Decimal("100")
    assert Converter(m).to_base(Decimal(1), "PALLET", ["2038"]).value.value == 40000


def test_csv_folder_gives_the_same_master(tmp_path, wb):
    a = wb().master
    b = read_master(sm.write_csv_dir(tmp_path / "csv")).master
    assert a == b


def test_missing_sheet_and_column(wb):
    s = {k: v for k, v in sm.SHEETS.items() if k != "Variants"}
    assert codes(wb(s)) == ["MISSING_SHEET"]
    s = dict(sm.SHEETS)
    s["Products"] = [("code", "description"), ("X", "y")]
    assert "MISSING_COLUMN" in codes(wb(s))


def test_float_factor_is_refused_but_whole_numbers_are_fine(wb):
    res = wb(with_rows("PackLevels", ("TC-200", "CTN", "PCS", 12.5, None, None, None)))
    assert codes(res) == ["BAD_VALUE"] and "floating-point" in res.errors[0].message and res.master is None
    res = wb(with_rows("PackLevels", ("TC-200", "CTN", "PCS", 500.0, None, None, None)))
    assert res.ok and res.master.pack_levels[-1].factor == Decimal(500)
    res = wb(with_rows("PackLevels", ("TC-200", "CTN", "PCS", "12.5", None, None, None)))
    assert res.ok and res.master.pack_levels[-1].factor == Decimal("12.5")


@pytest.mark.parametrize("factor", ["0", "-3", "1,000", "abc", "NaN"])
def test_bad_factors(wb, factor):
    assert codes(wb(with_rows("PackLevels", ("TC-200", "CTN", "PCS", factor, None, None, None)))) == ["BAD_VALUE"]


def test_unknown_references_and_duplicates(wb):
    assert codes(wb(with_rows("Variants", ("X-1", "NOPE", "", "", "")))) == ["UNKNOWN_PRODUCT"]
    assert codes(wb(with_rows("Variants", ("X-1", "TC-100", "", "", "BAG")))) == ["UNKNOWN_UOM"]
    assert codes(wb(with_rows("Variants", ("TC-100-S", "TC-100", "", "S", "")))) == ["DUPLICATE_KEY"]
    assert codes(wb(with_rows("PackLevels", ("NOPE", "CTN", "PCS", "5", None, None, None)))) == ["UNKNOWN_PRODUCT"]
    assert codes(wb(with_rows("PackLevels", ("TC-200", "CTN", "DRUM", "5", None, None, None)))) == ["UNKNOWN_UOM"]
    assert codes(wb(with_rows("PackLevels", ("2038", "BOX100", "PCS", "100", None, None, None)))) == ["DUPLICATE_KEY"]
    assert codes(wb(with_rows("UOMs", ("pcs!", "count", "", "")))) == ["BAD_VALUE"]
    assert codes(wb(with_rows("UOMs", ("BAG", "colour", "", "")))) == ["BAD_VALUE"]


def test_base_uom_rules(wb):
    assert codes(wb(with_rows("UOMs", ("EA", "count", "", "Y")))) == ["BASE_UOM"]  # two count bases
    s = with_rows("UOMs", ("M", "length", "Metre", ""))
    assert codes(wb(s)) == ["BASE_UOM"]  # length has no base


def test_inconsistent_conversion_paths_are_errors(wb):
    # CTN -> BOX100 -> PCS = 10 * 100 = 1000, but a direct CTN -> PCS row says 900
    res = wb(with_rows("PackLevels", ("2038", "CTN", "PCS", "900", None, None, None)))
    assert codes(res) == ["INCONSISTENT_CONVERSION"] and "2038" in res.errors[0].message
    # consistent redundant path is fine
    assert wb(with_rows("PackLevels", ("2038", "CTN", "PCS", "1000", None, None, None))).ok


def test_sku_level_override_is_checked_with_its_product_levels(wb):
    # SKU-specific CTN->BOX100 = 20 replaces the product's 10: consistent on its own
    assert wb(with_rows("PackLevels", ("2038-BLUE-XS", "CTN", "BOX100", "20", None, None, None))).ok
    # but a SKU-specific CTN->PCS = 1000 contradicts CTN->BOX100 10 x BOX100->PCS 100? No: 10 x 100 = 1000, fine.
    # A SKU row CTN->PCS = 2000 contradicts the product's 10 x 100.
    res = wb(with_rows("PackLevels", ("2038-BLUE-XS", "CTN", "PCS", "2000", None, None, None)))
    assert codes(res) == ["INCONSISTENT_CONVERSION"] and "2038-BLUE-XS" in res.errors[0].message


def test_effective_dated_change_is_not_a_conflict(wb):
    rows = [("2038", "BOX100", "PCS", "100", None, None, None),
            ("2038", "CTN", "BOX100", "10", None, None, "2027-01-01"),
            ("2038", "CTN", "BOX100", "12", 2, "2027-01-01", None)]
    res = wb(with_rows("PackLevels", *rows, replace=True))
    assert res.ok, res.problems
    from datetime import date

    conv_old = Converter(res.master, as_of=date(2026, 6, 1)).to_base(Decimal(1), "CTN", ["2038"])
    conv_new = Converter(res.master, as_of=date(2027, 6, 1)).to_base(Decimal(1), "CTN", ["2038"])
    assert (conv_old.value.value, conv_new.value.value) == (1000, 1200)


def test_cross_category_and_unused_product_are_warnings(wb):
    res = wb(with_rows("PackLevels", ("TC-100", "CTN", "KG", "12", None, None, None)))
    assert res.ok and {p.code for p in res.problems} == {"CROSS_CATEGORY_LEVEL"}
    res = wb(with_rows("Products", ("TC-999", "test", "no variants")))
    assert res.ok and {p.code for p in res.problems} == {"UNUSED_PRODUCT"}


def test_problems_carry_sheet_row_and_column(wb):
    res = wb(with_rows("PackLevels", ("TC-200", "CTN", "PCS", "abc", None, None, None)))
    (p,) = res.errors
    assert (p.sheet, p.row, p.column) == ("pack_levels", 6, "factor")
