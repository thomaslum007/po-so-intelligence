"""Appendix A benchmark at the normalization + validation level (no PDF parsing yet).

Feeds the PO *as written* (A.4) through assemble + validate and checks the A.2/A.4/A.5 expectations,
including the wrong-column trap (A.5 last paragraph, acceptance test §23.5 #8).
"""

from datetime import date
from decimal import Decimal

import pytest
from conftest import globex_raw, make_master

from po_core import issue_codes as ic
from po_core.assemble import assemble, converter_for
from po_core.models import Severity
from po_core.validation import ValidationContext, blocking, validate


def run(profile, *, wrong_column=False, master=None, **ctx_kw):
    master = master if master is not None else make_master()
    conv = converter_for(profile, master)
    order = assemble(globex_raw(wrong_column=wrong_column), profile, conv)
    ctx = ValidationContext(profile=profile, master=master, converter=conv, test_mode=True,
                            require_evidence=False, **ctx_kw)
    order.issues = validate(order, ctx)
    return order


def codes(order, line_no=None):
    return sorted(i.code for i in order.issues if line_no is None or i.line_no == line_no)


# --- A.2 header -----------------------------------------------------------------------------------

def test_header(globex_profile):
    h = run(globex_profile).header
    assert h.get("poNumber").value == "GX00000001"
    assert h.get("poDate").value == date(2026, 4, 16)
    assert h.get("poDate").raw == "16-Apr-26"
    assert h.delivery_type == "ETD"
    assert h.delivery_term == "Shortest Delivery Time"
    assert h.get("delivery").value == "ASAP"  # via deliveryTerm dictionary; no date invented
    assert h.get("incoterm").value == "FOB"
    assert h.get("specialInstructions").value == "Special Layering Method to remove from cuff"
    assert h.get("printedTotalQuantity").value == Decimal(10200)
    assert h.get("printedTotalPackages").value == Decimal(510)


# --- A.4 lines ------------------------------------------------------------------------------------

def test_lines(globex_profile):
    order = run(globex_profile)
    assert len(order.lines) == 5  # never collapsed into one record
    got = [(ln.value("productCode"), ln.value("colour"), ln.value("size"), ln.ordered_quantity, ln.ordered_uom,
            ln.base_quantity) for ln in order.lines]
    assert got == [
        ("2038", "BLUE", "XS", Decimal(1000), "BOX100", Decimal(100000)),
        ("2038", "BLUE", "S", Decimal(1600), "BOX100", Decimal(160000)),
        ("2038", "BLUE", "M", Decimal(5200), "BOX100", Decimal(520000)),
        ("2038", "BLUE", "L", Decimal(2400), None, None),  # /101P unknown -> not converted
        ("2038", "BLUE", "XL", Decimal(0), "BOX100", Decimal(0)),
    ]
    # Raw values are preserved alongside normalized ones (three layers, §12.5)
    ln1 = order.lines[0]
    assert (ln1.get("quantity").raw, ln1.get("uom").raw) == ("1,000", "/100P")
    assert ln1.sku_key == "2038-BLUE-XS"
    assert ln1.base_conversion.steps[0].factor == "100"


# --- A.4 / A.5 issues -----------------------------------------------------------------------------

def test_expected_issues(globex_profile):
    order = run(globex_profile)
    assert codes(order, line_no=None) == sorted([
        ic.DELIVERY_NOT_A_DATE,
        ic.UNKNOWN_DICTIONARY_VALUE,  # line 4 /101P
        ic.DICTIONARY_ENTRY_UNCONFIRMED,  # line 5 LL->XL (§27 #6)
        ic.ZERO_QUANTITY,  # line 5 (§27 #8)
    ])
    (unknown,) = [i for i in order.issues if i.code == ic.UNKNOWN_DICTIONARY_VALUE]
    assert unknown.line_no == 4 and unknown.blocking and unknown.evidence["raw"] == "/101P"
    assert [i.code for i in blocking(order.issues)] == [ic.UNKNOWN_DICTIONARY_VALUE]
    assert codes(order, 5) == sorted([ic.DICTIONARY_ENTRY_UNCONFIRMED, ic.ZERO_QUANTITY])


def test_arithmetic_and_totals_pass_on_correct_reading(globex_profile):
    order = run(globex_profile)
    bad = {ic.ROW_ARITHMETIC_MISMATCH, ic.COLUMN_TOTAL_MISMATCH, ic.CHECK_NOT_EVALUATED, ic.SKU_NOT_IN_MASTER,
           ic.PACK_CONSISTENCY_MISMATCH}
    assert not [i for i in order.issues if i.code in bad]


def test_wrong_column_is_caught_and_blocks(globex_profile):
    """Acceptance §23.5 #8: quantity read from 'ctn Q'TY'. Rows 1-4 fail row arithmetic and the
    quantity total is 510 vs printed 10,200. (Row 5 is 20 × 0 = 0 either way, so it passes; A.5's
    'every row fails' is slightly overstated for this document.)"""
    order = run(globex_profile, wrong_column=True)
    row_fail = [i.line_no for i in order.issues if i.code == ic.ROW_ARITHMETIC_MISMATCH]
    assert row_fail == [1, 2, 3, 4]
    (total,) = [i for i in order.issues if i.code == ic.COLUMN_TOTAL_MISMATCH]
    assert total.evidence == {"expected": "10200", "actual": "510"}
    assert all(i.blocking for i in order.issues if i.code in (ic.ROW_ARITHMETIC_MISMATCH,
                                                               ic.COLUMN_TOTAL_MISMATCH))


def test_pack_mismatch_without_override(globex_profile):
    """A.5 pack consistency: printed 20 BOX100/CTN vs standard 10 -> suggest a customer override."""
    order = run(globex_profile, master=make_master(with_override=False))
    pack = [i for i in order.issues if i.code == ic.PACK_CONSISTENCY_MISMATCH]
    assert [i.line_no for i in pack] == [1, 2, 3, 5]  # line 4 has no known UOM
    assert all(i.severity == Severity.WARNING and not i.blocking for i in pack)
    assert "override" in pack[0].recommended_action


def test_sku_not_in_master(globex_profile):
    m = make_master()
    m = m.model_copy(update={"variants": {k: v for k, v in m.variants.items() if k != "2038-BLUE-XL"}})
    order = run(globex_profile, master=m)
    (miss,) = [i for i in order.issues if i.code == ic.SKU_NOT_IN_MASTER]
    assert miss.line_no == 5 and miss.blocking


def test_profile_not_approved_blocks_outside_test_mode(globex_profile):
    master = make_master()
    conv = converter_for(globex_profile, master)
    order = assemble(globex_raw(), globex_profile, conv)
    issues = validate(order, ValidationContext(profile=globex_profile, master=master, converter=conv,
                                               require_evidence=False))
    assert ic.PROFILE_NOT_APPROVED in [i.code for i in blocking(issues)]


def test_duplicate_po_number(globex_profile):
    order = run(globex_profile, existing_po_numbers=frozenset({"GX00000001"}))
    assert ic.DUPLICATE_PO_NUMBER in codes(order)


def test_missing_evidence_flagged_when_required(globex_profile):
    master = make_master()
    conv = converter_for(globex_profile, master)
    order = assemble(globex_raw(), globex_profile, conv)
    issues = validate(order, ValidationContext(profile=globex_profile, master=master, converter=conv,
                                               test_mode=True))
    assert any(i.code == ic.MISSING_EVIDENCE for i in issues)


@pytest.mark.parametrize(("policy", "expect_issue", "expect_blocking"), [
    ("keep", False, False), ("flag", True, False), ("block", True, True)])
def test_zero_quantity_policy(globex_profile, policy, expect_issue, expect_blocking):
    p = globex_profile.model_copy(update={
        "policies": globex_profile.policies.model_copy(update={"zero_quantity": policy})})
    zq = [i for i in run(p).issues if i.code == ic.ZERO_QUANTITY]
    assert bool(zq) == expect_issue
    if zq:
        assert zq[0].blocking == expect_blocking


def test_order_serializes_to_json(globex_profile):
    js = run(globex_profile).model_dump_json()
    assert '"1,000"' in js and '"GX00000001"' in js


# --- OCR-read lines must be verified against master data (step 0.9 finding B3) ----------------------

def run_ocr(profile, *, ocr_lines, master="default", policy=None):
    from po_core.models import ExtractionMethod, Provenance

    if policy:
        profile = profile.model_copy(update={"policies": profile.policies.model_copy(
            update={"ocr_sku_master": policy})})
    m = make_master() if master == "default" else master
    order = assemble(globex_raw(), profile, converter_for(profile, m))
    for ln in order.lines:
        if ln.line_no in ocr_lines:
            c = ln.cells["productCode"]
            ln.cells["productCode"] = c.model_copy(update={"provenance": Provenance(
                method=ExtractionMethod.OCR, page=1)})
    ctx = ValidationContext(profile=profile, master=m, converter=converter_for(profile, m), test_mode=True,
                            require_evidence=False)
    order.issues = validate(order, ctx)
    return order


def _ocr_issues(order):
    return [i for i in order.issues if i.code == ic.OCR_SKU_NOT_VERIFIED]


def test_ocr_lines_with_known_skus_pass(globex_profile):
    assert not _ocr_issues(run_ocr(globex_profile, ocr_lines={1, 2, 3, 4, 5}))


def test_ocr_without_master_blocks_the_order(globex_profile):
    order = run_ocr(globex_profile, ocr_lines={2}, master=None)
    (i,) = _ocr_issues(order)
    assert i.blocking and i.line_no is None and i.evidence["lines"] == [2]  # document-level: order stops


def test_native_lines_without_master_only_warn(globex_profile):
    order = run_ocr(globex_profile, ocr_lines=set(), master=None)
    assert not _ocr_issues(order)
    assert [i for i in order.issues if i.code == ic.CHECK_NOT_EVALUATED and not i.blocking]


def test_ocr_line_with_unknown_sku_blocks(globex_profile):
    m = make_master()
    m = m.model_copy(update={"variants": {k: v for k, v in m.variants.items() if k != "2038-BLUE-S"}})
    order = run_ocr(globex_profile, ocr_lines={2}, master=m)
    (i,) = _ocr_issues(order)
    assert i.blocking and i.line_no == 2 and i.evidence["sku"] == "2038-BLUE-S"
    assert not [x for x in order.issues if x.code == ic.SKU_NOT_IN_MASTER and x.line_no == 2]  # not reported twice


def test_ocr_sku_policy_warn_is_configurable(globex_profile):
    (i,) = _ocr_issues(run_ocr(globex_profile, ocr_lines={2}, master=None, policy="warn"))
    assert not i.blocking


def test_ocr_sku_policy_defaults_to_block(globex_profile):
    assert globex_profile.policies.ocr_sku_master == "block"
