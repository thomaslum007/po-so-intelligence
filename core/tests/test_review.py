"""Reviewer corrections and the reconciliation summary (step 3.1). Synthetic data only."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "fixtures"))
import synthetic_master as sm
from synthetic_po import write_po

from po_core import issue_codes as ic
from po_core.masterdata import read_master
from po_core.models import EditInfo
from po_core.pipeline import process_with_raw, rebuild
from po_core.profiles.loader import load_profile
from po_core.review import AddedLine, CellEdit, Corrections, reconcile

pytest.importorskip("pdfplumber")
FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def ed(reason=None):
    return EditInfo(original_raw=None, editor="tester", edited_at=datetime(2026, 12, 3, tzinfo=UTC), reason=reason)


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    d = tmp_path_factory.mktemp("rv")
    profile = load_profile(FIX / "profiles" / "TESTCO" / "v1.json").model_copy(update={"status": "approved"})
    master = read_master(sm.write_workbook(d / "m.xlsx")).master
    raw, order = process_with_raw(write_po(d / "po.pdf"), profile, master)
    return profile, master, raw, order


def codes(order):
    return [i.code for i in order.issues]


def test_lines_get_stable_keys(setup):
    _, _, _, order = setup
    assert [ln.key for ln in order.lines] == ["r1", "r2", "r3"]
    assert codes(order) == []


def test_cell_edit_recomputes_derived_values_and_keeps_evidence(setup):
    profile, master, raw, order = setup
    c = Corrections(lines={"r3": {"size": CellEdit(raw="M", edit=ed("misread"))}})
    o = rebuild(raw, profile, master, c)
    ln = o.lines[2]
    assert ln.sku_key == "TC-200-M"  # derived from the corrected size
    cell = ln.cells["size"]
    assert (cell.raw, cell.value, cell.edit.original_raw, cell.edit.original_value) == ("M", "M", "L", "L")
    assert cell.provenance == order.lines[2].cells["size"].provenance  # evidence still points at the document
    assert cell.edit.reason == "misread"
    assert [(i.code, i.line_no) for i in o.issues] == [(ic.SKU_NOT_IN_MASTER, 3)]  # TC-200-M is not a variant


def test_quantity_edit_is_canonical_and_rechecks_totals(setup):
    profile, master, raw, _ = setup
    o = rebuild(raw, profile, master, Corrections(lines={"r1": {"quantity": CellEdit(raw="1300", edit=ed())}}))
    assert o.lines[0].ordered_quantity == Decimal(1300) and o.lines[0].base_quantity == Decimal(1300)
    assert codes(o) == [ic.COLUMN_TOTAL_MISMATCH]
    r = {x.check: x for x in reconcile(o, profile)}
    assert r["columnTotal"].status == "mismatch" and r["columnTotal"].detail == "2600 / printed 2500"
    # the document's own format ("1,300") is not accepted as manual input: canonical form only, never a guess
    o = rebuild(raw, profile, master, Corrections(lines={"r1": {"quantity": CellEdit(raw="1,300", edit=ed())}}))
    assert ic.MANUAL_VALUE_INVALID in codes(o) and o.lines[0].ordered_quantity is None


@pytest.mark.parametrize(("field", "text", "value", "ok"), [
    ("size", "s", "S", True),  # dictionary key, case-insensitive like the document path
    ("size", "XL", None, False),  # not a key or value
    ("uom", "CTN", "CTN", True),  # registry code
    ("uom", "BAG", None, False),
    ("quantity", "12.50", Decimal("12.50"), True),
    ("quantity", "1e3", None, False),
])
def test_manual_parsing(setup, field, text, value, ok):
    profile, master, raw, _ = setup
    o = rebuild(raw, profile, master, Corrections(lines={"r1": {field: CellEdit(raw=text, edit=ed())}}))
    cell = o.lines[0].cells[field]
    assert cell.value == value
    assert (not any(p.code == ic.MANUAL_VALUE_INVALID for p in cell.problems)) == ok


def test_header_date_edit(setup):
    profile, master, raw, _ = setup
    o = rebuild(raw, profile, master, Corrections(header={"poDate": CellEdit(raw="2026-12-05", edit=ed())}))
    assert o.header.cells["poDate"].value == date(2026, 12, 5)
    o = rebuild(raw, profile, master, Corrections(header={"poDate": CellEdit(raw="05/12/2026", edit=ed())}))
    assert o.header.cells["poDate"].value is None and ic.MANUAL_VALUE_INVALID in codes(o)


def test_add_and_delete_lines(setup):
    profile, master, raw, _ = setup
    c = Corrections(
        added=[AddedLine(key="a1", after="r1", edit=ed("line missed by extraction"))],
        lines={"a1": {"productCode": CellEdit(raw="TC-100", edit=ed()), "size": CellEdit(raw="S", edit=ed()),
                      "quantity": CellEdit(raw="100", edit=ed())}},
        deleted={"r3": ed("duplicate row")})
    o = rebuild(raw, profile, master, c)
    assert [(ln.line_no, ln.key, ln.sku_key) for ln in o.lines] == [
        (1, "r1", "TC-100-S"), (2, "a1", "TC-100-S"), (3, "r2", "TC-100-M")]
    assert o.lines[1].ordered_uom == "PCS"  # customer default UOM applies to added lines too
    assert o.lines[1].cells["quantity"].provenance.method == "manual"
    assert ic.MISSING_EVIDENCE not in codes(o)  # manual cells are not "missing evidence": the edit is recorded
    # 1200 + 100 + 800 = 2100 vs printed 2500; duplicate SKU is reported
    assert set(codes(o)) == {ic.COLUMN_TOTAL_MISMATCH, ic.DUPLICATE_SKU_ON_PO}


def test_reconcile_ok_and_not_evaluated(setup):
    profile, _, raw, order = setup
    r = {x.check: x for x in reconcile(order, profile)}
    assert r["columnTotal"].status == "ok" and r["columnTotal"].detail == "2500 / printed 2500"
    assert r["skuMaster"].status == "ok" and r["skuMaster"].detail == "3/3 lines"
    no_master = rebuild(raw, profile, None)
    assert {x.check: x.status for x in reconcile(no_master, profile)}["skuMaster"] == "notEvaluated"


def test_reconcile_counts_lines_without_sku_as_unverified(setup):
    profile, master, raw, _ = setup
    o = rebuild(raw, profile, master, Corrections(lines={"r3": {"size": CellEdit(raw=None, edit=ed())}}))
    r = {x.check: x for x in reconcile(o, profile)}["skuMaster"]
    assert (r.status, r.detail, r.lines) == ("mismatch", "2/3 lines", [3])


def test_sellable_and_sku_checks_are_not_evaluated_without_master(setup):
    profile, _, raw, _ = setup
    o = rebuild(raw, profile, None)
    assert {x.check: x.status for x in reconcile(o, profile, has_master=False)}["skuMaster"] == "notEvaluated"


def test_only_reading_problems_can_be_acknowledged():
    from po_core.models import Severity, ValidationIssue
    from po_core.review import acknowledge

    issues = [ValidationIssue(code=ic.ROWS_AFTER_TOTAL, severity=Severity.ERROR, blocking=True, message="m"),
              ValidationIssue(code=ic.COLUMN_TOTAL_MISMATCH, severity=Severity.ERROR, blocking=True, message="t")]
    out = acknowledge(issues, {ic.ROWS_AFTER_TOTAL: ed("checked"), ic.COLUMN_TOTAL_MISMATCH: ed("nope")})
    assert [(i.code, i.blocking) for i in out] == [(ic.ROWS_AFTER_TOTAL, False), (ic.COLUMN_TOTAL_MISMATCH, True)]
    assert "acknowledged by tester: checked" in out[0].message
