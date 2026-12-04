"""Extraction features added for more customer layouts (step 0.9 prep):

touching-word merge, separated-colon labels, multi-row headers, description-on-next-row lines
(dataRequires + continuation), derive rules, separator rows, quantity-with-UOM totals, and
rowArithmetic with a constant. Synthetic data only; tests against real POs live in a git-ignored
``test_real_pos_local.py``.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_extraction import row

from po_core import issue_codes as ic
from po_core.documents.layout import cluster_rows
from po_core.documents.model import Page, ParsedDocument, TextLayer, Word, norm_text
from po_core.extraction import extract
from po_core.extraction.header import PageRows, extract_field
from po_core.extraction.text import cell_text
from po_core.models import BBox
from po_core.pipeline import process
from po_core.profiles.loader import load_profile
from po_core.profiles.model import HeaderFieldRule, RowArithmeticCheck

REPO = Path(__file__).resolve().parents[2]
TWO_ROW_PROFILE = REPO / "tests" / "fixtures" / "two_row_profile.json"


def w(text: str, x0: float, x1: float, top: float = 100) -> Word:
    return Word(text=text, norm=norm_text(text), bbox=BBox(x0=x0, top=top, x1=x1, bottom=top + 8), page=1)


def doc(words: list[Word]) -> ParsedDocument:
    page = Page(number=1, width=595, height=842, words=words, rules=[], char_count=900, text_layer=TextLayer.GOOD)
    return ParsedDocument(sha256="0" * 64, source_name="synthetic.pdf", content_type="application/pdf",
                          parser="synthetic", pages=[page])


# ---------------------------------------------------------------------------
# Small units
# ---------------------------------------------------------------------------


def test_touching_words_are_one_token_but_spaced_words_are_not():
    assert cell_text([w("1", 462, 466), w(",820", 466, 481)]) == "1,820"
    assert cell_text([w("3", 468, 473), w("20", 473.2, 482)]) == "320"
    assert cell_text([w("9,800", 287, 315), w("boxes", 320, 347)]) == "9,800 boxes"
    # same x but a different line: never glued
    assert cell_text([w("6", 473, 477, top=100), w("0", 477, 482, top=120)]) == "6 0"


def test_separated_colon_label():
    words = [w("RETD", 47, 60), w(":", 143, 145), w("Target", 146, 162), w("June", 164, 175), w("2026", 176, 189)]
    rule = HeaderFieldRule(aliases=["RETD"], strategy="labelRight", type="text")
    hv = extract_field(rule, [PageRows(1, cluster_rows(words))], {})
    assert hv is not None and hv.cell.raw == "Target June 2026"


def test_row_arithmetic_needs_exactly_two_terms():
    RowArithmeticCheck(type="rowArithmetic", factors=["printedPackageCount"], constant=Decimal(50), result="quantity")
    RowArithmeticCheck(type="rowArithmetic", factors=["printedPackQty", "printedPackageCount"], result="quantity")
    with pytest.raises(ValidationError):
        RowArithmeticCheck(type="rowArithmetic", factors=["printedPackageCount"], result="quantity")
    with pytest.raises(ValidationError):
        RowArithmeticCheck(type="rowArithmetic", factors=["printedPackQty", "printedPackageCount"],
                           constant=Decimal(2), result="quantity")


# ---------------------------------------------------------------------------
# Two-row lines (synthetic): description on the row below the quantity
# ---------------------------------------------------------------------------


def two_row_po(*, stray_amount_row: bool = False, total: str = "9,810 boxes") -> ParsedDocument:
    ws: list[Word] = []
    ws += row(100, (400, "DATE"), (440, "April 03, 2026"))
    ws += row(112, (400, "NO."), (440, "T-1"))
    ws += row(200, (35, "Code"), (298, "Quantity"), (391, "Unit Price"), (501, "Amount"))
    ws += row(212, (35, "Description"))
    ws += row(230, (29, "4900000000017"), (128, "900001"), (287, "9,800 boxes"), (413, "US$7.500"),
              (507, "US$73,500.00"))
    ws += row(242, (35, "Nitrile glove Powder Free white SS (300pcs)"))
    ws += row(254, (29, "4900000000024"), (128, "900003"), (287, "10 boxes"), (413, "US$7.500"), (507, "US$75.00"))
    ws += row(266, (35, "Nitrile glove Powder Freewhite M (300pcs)"))
    if stray_amount_row:
        ws += row(272, (507, "US$1.00"))
    ws += row(278, (29, "-------------------------------------------------------------------------"))
    ws += row(290, (29, "TOTAL:"), (282, total), (452, "FOB"), (501, "US$73,575.00"))
    ws += row(302, (282, "*************"))
    return doc(ws)


@pytest.fixture
def two_row_profile():
    return load_profile(TWO_ROW_PROFILE)


def test_two_row_lines_continuation_and_derive(two_row_profile):
    raw = extract(two_row_po(), two_row_profile)
    assert len(raw.lines) == 2
    first = raw.lines[0].cells
    assert first["barcode"].raw == "4900000000017"
    assert first["productCode"].raw == "900001"
    assert first["description"].raw == "Nitrile glove Powder Free white SS (300pcs)"
    assert (first["size"].raw, first["colour"].raw) == ("SS", "white")
    assert (raw.lines[1].cells["size"].raw, raw.lines[1].cells["colour"].raw) == ("M", "white")  # "Freewhite"
    # derived values keep the evidence of the text they came from
    assert first["productCode"].provenance.column == "barcode->productCode"
    assert first["size"].provenance.page == 1
    # header band row "Description", the "-----" separator and the "****" row are not lines/comments/issues
    assert raw.comments == []
    assert not [i for i in raw.extraction_issues if i.code in (ic.UNKNOWN_ROW, ic.ROWS_AFTER_TOTAL)]
    assert raw.header["printedTotalQuantity"].raw == "9,810"


def test_two_row_lines_validate_end_to_end(two_row_profile, tmp_path):
    order = _process_doc(two_row_po(), two_row_profile)
    assert [(ln.value("productCode"), ln.value("colour"), ln.value("size"), ln.ordered_quantity, ln.ordered_uom)
            for ln in order.lines] == [("900001", "WHITE", "XS", Decimal(9800), "BOX300"),
                                       ("900003", "WHITE", "M", Decimal(10), "BOX300")]
    assert order.header.get("poDate").value == date(2026, 4, 3)
    bad = {ic.COLUMN_TOTAL_MISMATCH, ic.PRICE_ARITHMETIC_MISMATCH, ic.CHECK_NOT_EVALUATED}
    assert not [i for i in order.issues if i.code in bad and "SKU master" not in i.message]


def test_wrong_printed_total_is_caught(two_row_profile):
    order = _process_doc(two_row_po(total="9,900 boxes"), two_row_profile)
    assert [i.code for i in order.issues if i.code == ic.COLUMN_TOTAL_MISMATCH] == [ic.COLUMN_TOTAL_MISMATCH]


def test_numeric_row_without_required_field_is_not_merged_silently(two_row_profile):
    raw = extract(two_row_po(stray_amount_row=True), two_row_profile)
    assert len(raw.lines) == 2
    assert "US$1.00" not in raw.lines[1].cells["description"].raw
    (unk,) = [i for i in raw.extraction_issues if i.code == ic.UNKNOWN_ROW]
    assert "US$1.00" in unk.message


def _process_doc(d: ParsedDocument, profile):
    class _Fixed:
        def parse(self, path):  # DocumentParserAdapter stand-in
            return d

    return process(Path("synthetic.pdf"), profile, None, parser=_Fixed(), test_mode=True)
