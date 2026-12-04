"""Step 0.8: the scorer must detect wrong, silent, missed and extra lines, and skip undecided truth."""

from test_globex import run

from po_core.scoring import GroundTruth, report_markdown, score


def truth(lines, header=None, status="verified"):
    return GroundTruth(document="x.pdf", customer="GLOBEX", status=status, labelled_by="test",
                       header=header or {"poNumber": "GX00000001", "poDate": "2026-04-16"}, lines=lines)


GOOD = [
    {"productCode": "2038", "colour": "BLUE", "size": "XS", "quantity": "1000", "uom": "BOX100"},
    {"productCode": "2038", "colour": "BLUE", "size": "S", "quantity": "1600", "uom": "BOX100"},
    {"productCode": "2038", "colour": "BLUE", "size": "M", "quantity": "5200", "uom": "BOX100"},
    {"productCode": "2038", "colour": "BLUE", "size": "L", "quantity": "2400", "uom": None},
    {"productCode": "2038", "colour": "BLUE", "size": None, "quantity": "0", "uom": "BOX100"},
]


def test_all_correct_and_undecided_not_scored(globex_profile):
    s = score(run(globex_profile), truth(GOOD))
    assert s.header_acc == (2, 2)
    assert s.line_field_acc == (23, 23)  # 25 values minus 2 undecided (None)
    assert s.lines_all_correct == 5 and not s.missed_lines and not s.extra_lines and not s.silent_errors


def test_wrong_but_flagged_is_not_silent(globex_profile):
    lines = [dict(ln) for ln in GOOD]
    lines[3]["uom"] = "BOX100"  # business truth: /101P was a typo. System has None but flagged line 4.
    s = score(run(globex_profile), truth(lines))
    (wrong,) = [f for f in s.fields if f.correct is False]
    assert (wrong.scope, wrong.field, wrong.flagged) == ("line 4", "uom", True)
    assert not s.silent_errors


def test_silent_error_detected(globex_profile):
    lines = [dict(ln) for ln in GOOD]
    lines[0]["quantity"] = "1001"  # system says 1000, no issue on line 1
    s = score(run(globex_profile), truth(lines))
    (silent,) = s.silent_errors
    assert (silent.scope, silent.field) == ("line 1", "quantity")
    assert "**NO**" in report_markdown([s], "t")


def test_missed_and_extra_lines(globex_profile):
    lines = [*GOOD[:2], {"productCode": "9999", "colour": "RED", "size": "M", "quantity": "1", "uom": "PCS"},
             *GOOD[2:4]]  # line 5 omitted from truth -> extra system line
    s = score(run(globex_profile), truth(lines))
    assert s.missed_lines == [3]
    assert s.extra_lines == [5]


def test_draft_truth_is_labelled_in_report(globex_profile):
    md = report_markdown([score(run(globex_profile), truth(GOOD, status="draft"))], "t")
    assert "Draft ground truth" in md


def test_missed_line_is_silent_unless_document_blocked(globex_profile):
    from po_core import issue_codes as ic
    from po_core.models import Severity, ValidationIssue

    lines = [*GOOD, {"productCode": "9999", "colour": "RED", "size": "M", "quantity": "1", "uom": "PCS"}]
    order = run(globex_profile)
    order.issues = [i for i in order.issues if not (i.blocking and i.line_no is None)]
    s = score(order, truth(lines))
    assert s.missed_lines == [6] and {f.scope for f in s.silent_errors} == {"line 6"}

    order.issues.append(ValidationIssue(code=ic.TABLE_NOT_FOUND, severity=Severity.ERROR, blocking=True, message="t"))
    assert not score(order, truth(lines)).silent_errors


def test_misread_line_counts_as_flagged_only_if_its_slot_is_blocked(globex_profile):
    from po_core import issue_codes as ic
    from po_core.models import Severity, ValidationIssue

    lines = [dict(x) for x in GOOD]
    lines[1]["productCode"] = "2O38"  # truth differs from what was extracted -> missed line 2 + extra line 2
    order = run(globex_profile)
    order.issues = [i for i in order.issues if not i.blocking]
    s = score(order, truth(lines))
    assert s.missed_lines == [2] and s.extra_lines == [2] and s.silent_errors

    order.issues.append(ValidationIssue(code=ic.OCR_SKU_NOT_VERIFIED, severity=Severity.ERROR, blocking=True,
                                        message="t", line_no=4))  # another slot: still silent
    assert score(order, truth(lines)).silent_errors
    order.issues.append(ValidationIssue(code=ic.OCR_SKU_NOT_VERIFIED, severity=Severity.ERROR, blocking=True,
                                        message="t", line_no=2))
    assert not score(order, truth(lines)).silent_errors
