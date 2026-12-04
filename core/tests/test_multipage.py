"""§23.5 #5: a multi-page PO with repeated headers and a total row (synthetic PDF, real text layer)."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

from po_core import issue_codes as ic
from po_core.documents.pdf import PdfPlumberParser
from po_core.extraction import extract
from po_core.pipeline import rebuild
from po_core.profiles import load_profile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "fixtures"))
from synthetic_po import write_po

FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "profiles" / "TESTCO" / "v1.json"
LINES = [("TC-100", "S", "100"), ("TC-100", "M", "200"), ("TC-100", "L", "300"),
         ("TC-200", "S", "400"), ("TC-200", "M", "500"), ("TC-200", "L", "600"), ("TC-300", "S", "700")]


@pytest.mark.parametrize("repeat_header", [True, False])
def test_lines_run_over_three_pages(tmp_path, repeat_header):
    pdf = write_po(tmp_path / "mp.pdf", lines=LINES, total="2,800", lines_per_page=3, repeat_header=repeat_header)
    doc = PdfPlumberParser().parse(pdf)
    assert len(doc.pages) == 3
    profile = load_profile(FIX)
    o = rebuild(extract(doc, profile), profile, None, test_mode=True)
    assert [(ln.cells["productCode"].value, ln.cells["quantity"].value) for ln in o.lines] == \
        [(c, Decimal(q)) for c, _, q in LINES]
    # repeated table headers and page headers are not read as lines; every line keeps its own page
    assert [ln.cells["quantity"].provenance.page for ln in o.lines] == [1, 1, 1, 2, 2, 2, 3]
    assert o.header.get("poNumber").value == "T-1001"
    assert not [i for i in o.issues if i.blocking], [i.code for i in o.issues if i.blocking]
    assert not any(i.code == ic.COLUMN_TOTAL_MISMATCH for i in o.issues)


def test_a_line_lost_between_pages_is_caught_by_the_total(tmp_path):
    """The printed total still includes the line the document lost: the totals check blocks."""
    pdf = write_po(tmp_path / "mp.pdf", lines=LINES[:-1], total="2,800", lines_per_page=3)
    profile = load_profile(FIX)
    o = rebuild(extract(PdfPlumberParser().parse(pdf), profile), profile, None, test_mode=True)
    assert len(o.lines) == 6
    assert any(i.code == ic.COLUMN_TOTAL_MISMATCH and i.blocking for i in o.issues)
