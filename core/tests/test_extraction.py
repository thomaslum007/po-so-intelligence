"""Step 0.7: header rules, table parser, layout D, end-to-end pipeline.

Synthetic tests build pages from hand-placed words. Tests on the real benchmark PDFs are in a
git-ignored ``*_local.py`` file.
"""


import pytest

from po_core import issue_codes as ic
from po_core.documents.model import Page, ParsedDocument, Rule, TextLayer, Word, norm_text
from po_core.extraction import extract
from po_core.models import BBox

# ---------------------------------------------------------------------------
# Synthetic page builder
# ---------------------------------------------------------------------------

CHAR_W = 4.5


def row(top: float, *items: tuple[float, str]) -> list[Word]:
    """items: (x0, text). Words within one item are split on spaces and laid out left to right."""
    out = []
    for x0, text in items:
        x = x0
        for t in text.split(" "):
            w = len(t) * CHAR_W
            out.append(Word(text=t, norm=norm_text(t), bbox=BBox(x0=x, top=top, x1=x + w, bottom=top + 8), page=1))
            x += w + 2.5
    return out


# Column x positions modelled on GLBX 1
X = {"code": 98, "desc": 129, "color": 274, "size": 307, "pk": 339, "qty": 366, "unit": 395, "price": 425,
     "amount": 470, "ctn": 518}


def globex_like_page(*, with_rules: bool = True, after_total: bool = False, glued: bool = False) -> ParsedDocument:
    words = []
    words += row(150, (100, "To: Customer Sdn Bhd"), (438, "DATE"), (460, "16-Apr-26"))
    words += row(200, (453, "F・O№"), (487, "GX00000001"))
    words += row(222, (474, "FOB"))
    words += row(232, (X["code"], "Item№"), (177, "description"), (X["color"], "color"), (305, "size"),
                 (329, "Q'TY/ctn"), (X["qty"], "Q'TY"), (396, "UNIT"), (X["price"], "PRICE"), (467, "AMOUNT"),
                 (518, "ｃｔｎ Q'TY"))
    data = [
        ("Nitrile Gloves LONG", "XS", "1,000", "/100P", "50"),
        ("(Powder Free-Finger)", "S", "1,600", "/100P", "80"),
        ("(M6.2±0.2g)", "M", "5,200", "/101P", "260"),
    ]
    top = 242
    for desc, size, qty, unit, ctn in data:
        words += row(top, (X["code"], "#2038"), (X["desc"], desc), (X["color"], "blue"), (X["size"], size),
                     (X["pk"], "20"), (X["qty"], qty), (X["unit"], unit), (X["price"], "$0.000"),
                     (X["amount"], "$0.00"), (X["ctn"], ctn))
        top += 10
    words += row(top, (X["qty"] - 4, "7,800"), (X["unit"] + 15, "total"), (X["amount"], "$0.00"), (X["ctn"], "390"))
    top += 10
    if after_total:
        words += row(top, (X["code"], "#2060"), (X["desc"], "Inner Box"), (X["color"], "White"), (X["size"], "XS"),
                     (X["ctn"], "1300 pcs"))
        top += 10
    if glued:
        words += row(top + 10, (98, "SHIPMENT：ETD"), (160, "Shortest Delivery Time"))
    else:
        words += row(top + 10, (98, "SHIPMENT："), (142, "ETD"), (160, "Shortest Delivery Time"))
    words += row(top + 20, (98, "REMARKS："), (160, "Special Layering Method"))
    words += row(top + 30, (160, "unit price include packing charge."))
    words += row(top + 40, (160, "20 FCL"))

    rules = []
    if with_rules:  # vertical borders spanning the header row, as Excel draws them
        for x in [96, 127, 266, 296, 327, 358, 389, 420, 452, 514, 549]:
            rules.append(Rule(orientation="v", x0=x, top=230, x1=x, bottom=242))
    page = Page(number=1, width=612, height=792, words=words, rules=rules, char_count=900,
                text_layer=TextLayer.GOOD)
    return ParsedDocument(sha256="0" * 64, source_name="synthetic.pdf", content_type="application/pdf",
                          parser="synthetic", pages=[page])


# ---------------------------------------------------------------------------
# Synthetic tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("with_rules", [True, False])
def test_layout_d_lines_and_group(globex_profile, with_rules):
    raw = extract(globex_like_page(with_rules=with_rules), globex_profile)
    assert [ln.cells["quantity"].raw for ln in raw.lines] == ["1,000", "1,600", "5,200"]
    assert [ln.cells["printedPackageCount"].raw for ln in raw.lines] == ["50", "80", "260"]  # not confused with Q'TY
    assert [ln.cells["size"].raw for ln in raw.lines] == ["XS", "S", "M"]
    assert "descriptionFragment" not in raw.lines[0].cells  # fragments go to the product group, not lines
    (g,) = raw.product_groups
    assert g.description == "Nitrile Gloves LONG (Powder Free-Finger) (M6.2±0.2g)"
    assert {ln.product_group_id for ln in raw.lines} == {"G1"}


def test_header_fields(globex_profile):
    raw = extract(globex_like_page(), globex_profile)
    h = {k: c.raw for k, c in raw.header.items()}
    assert h["poNumber"] == "GX00000001"  # label 'F・O№' matched via NFKC
    assert h["poDate"] == "16-Apr-26"
    assert h["delivery"] == "Shortest Delivery Time"
    assert raw.delivery_type == "ETD"  # from the value prefix
    assert h["specialInstructions"] == "Special Layering Method\nunit price include packing charge.\n20 FCL"
    assert h["incoterm"] == "FOB"
    assert (h["printedTotalQuantity"], h["printedTotalPackages"]) == ("7,800", "390")


def test_glued_label_and_prefix(globex_profile):
    raw = extract(globex_like_page(glued=True), globex_profile)
    assert raw.header["delivery"].raw == "Shortest Delivery Time"
    assert raw.delivery_type == "ETD"


def test_provenance_on_every_table_cell(globex_profile):
    raw = extract(globex_like_page(), globex_profile)
    for ln in raw.lines:
        for f, c in ln.cells.items():
            assert c.provenance and c.provenance.page == 1 and c.provenance.bbox, f
            assert c.provenance.column is not None


def test_rows_after_total_never_dropped_silently(globex_profile):
    raw = extract(globex_like_page(after_total=True), globex_profile)
    (iss,) = [i for i in raw.extraction_issues if i.code == ic.ROWS_AFTER_TOTAL]
    assert iss.blocking and "#2060" in iss.evidence["rows"][0]
    assert len(raw.lines) == 3


def test_rows_after_total_warn_policy(globex_profile):
    lt = globex_profile.line_table
    p = globex_profile.model_copy(update={"line_table": lt.model_copy(update={
        "row_rules": lt.row_rules.model_copy(update={"after_total_rows": "warn"})})})
    (iss,) = [i for i in extract(globex_like_page(after_total=True), p).extraction_issues
              if i.code == ic.ROWS_AFTER_TOTAL]
    assert not iss.blocking


def test_table_not_found(globex_profile):
    lt = globex_profile.line_table
    p = globex_profile.model_copy(update={"line_table": lt.model_copy(update={"header_anchors": ["NoSuchLabel"]})})
    raw = extract(globex_like_page(), p)
    assert [i.code for i in raw.extraction_issues if i.blocking] == [ic.TABLE_NOT_FOUND]
    assert raw.lines == []


def test_unimplemented_layout_is_blocking_not_silent(globex_profile):
    lt = globex_profile.line_table
    p = globex_profile.model_copy(update={"line_table": lt.model_copy(update={"layout": "grouped"})})
    raw = extract(globex_like_page(), p)
    assert any(i.code == ic.LAYOUT_NOT_IMPLEMENTED and i.blocking for i in raw.extraction_issues)


def test_page_needing_ocr_is_blocking(globex_profile):
    doc = globex_like_page()
    scanned = Page(number=2, width=612, height=792, text_layer=TextLayer.EMPTY, text_layer_reasons=["no text"])
    doc = doc.model_copy(update={"pages": [*doc.pages, scanned]})
    raw = extract(doc, globex_profile)
    assert any(i.code == ic.PAGE_NEEDS_OCR and i.blocking for i in raw.extraction_issues)


def test_size_attribute_flagged_until_meaning_set(globex_profile):
    raw = extract(globex_like_page(), globex_profile)
    flagged = [i for i in raw.extraction_issues if i.code == ic.SIZE_ATTRIBUTE_UNCONFIRMED]
    assert [i.line_no for i in flagged] == [3]
