"""Reviewer corrections (§16, §17.1) and the reconciliation summary (§16.1 banner).

A correction never edits a stored value. ``Corrections`` collects recorded edits; ``assemble(raw, profile, conv,
corrections)`` rebuilds the order from the raw extraction plus the edits with the same deterministic code, so
derived values (SKU key, base quantity, conversions) always recompute and can never be typed in (§12.8).

Manual input is parsed in one **canonical** form, independent of the customer's document format, so nothing is
guessed: numbers ``1234.5`` (optional leading minus, dot decimal, no thousands separator), dates ``YYYY-MM-DD``,
dictionary fields take a dictionary key or one of its values, UOMs a dictionary key/value or a registry code.
Anything else gives a ``MANUAL_VALUE_INVALID`` problem on the cell.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import Field

from po_core import issue_codes as ic
from po_core.models import EditInfo, Order, Provenance, Severity, ValidationIssue, _Model
from po_core.normalize import Outcome, lookup, transform_code
from po_core.normalize.outcome import problem
from po_core.profiles.model import (
    NUMERIC_LINE_FIELDS,
    ColumnTotalCheck,
    FieldType,
    LineCountCheck,
    LineField,
    MatrixRowTotalCheck,
    PackConsistencyCheck,
    PriceArithmeticCheck,
    Profile,
    RowArithmeticCheck,
    SellableUomCheck,
    SkuMasterCheck,
)
from po_core.uom.masterdata import UomRegistry

# Line fields a reviewer may edit. Derived values (skuKey, baseQuantity) are not here on purpose (§12.8).
EDITABLE_LINE_FIELDS = frozenset(f.value for f in LineField) - {LineField.IGNORE, LineField.QUANTITY_WITH_UOM}
DERIVED_FIELDS = frozenset({"skuKey", "baseQuantity", "baseUom"})
MAX_INPUT = 500


class CellEdit(_Model):
    raw: str | None  # what the reviewer typed (canonical form), or document text for an LLM edit; None clears
    edit: EditInfo
    provenance: Provenance | None = None  # LLM edits: where the evidence check found the text


class LlmApplied(_Model):
    """An LLM proposal applied by a reviewer, with the disagreements found when reconciling it (§10.2)."""

    job_id: int
    disagreements: list[str] = Field(default_factory=list)
    edit: EditInfo


class AddedLine(_Model):
    key: str  # "a1", "a2", ...
    after: str | None = None  # insert after this line key; None = at the end
    edit: EditInfo


class Corrections(_Model):
    header: dict[str, CellEdit] = Field(default_factory=dict)
    lines: dict[str, dict[str, CellEdit]] = Field(default_factory=dict)  # line key -> field -> edit
    added: list[AddedLine] = Field(default_factory=list)
    deleted: dict[str, EditInfo] = Field(default_factory=dict)
    acknowledged: dict[str, EditInfo] = Field(default_factory=dict)  # extraction issue code -> who/why
    llm: list[LlmApplied] = Field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.header or self.lines or self.added or self.deleted or self.acknowledged or self.llm)


# Issues about *how the document was read* that a reviewer resolves by checking the document (and, if needed, adding
# or correcting lines), then acknowledging with a reason. Business checks (arithmetic, totals, SKU, policies) and
# unread pages are never acknowledged: they are fixed by corrections, or overridden under §16.6.
ACKNOWLEDGEABLE = frozenset({ic.ROWS_AFTER_TOTAL, ic.UNKNOWN_ROW, ic.TABLE_COMMENT_ROW, ic.WORD_CROSSES_COLUMN,
                             ic.TOTAL_ROW_NOT_FOUND, ic.SIZE_ATTRIBUTE_UNCONFIRMED, ic.LLM_RECONCILIATION})


def acknowledge(issues: list[ValidationIssue], acknowledged: dict[str, EditInfo]) -> list[ValidationIssue]:
    """Acknowledged extraction issues stay visible, as non-blocking info naming who resolved them and why."""
    out = []
    for i in issues:
        e = acknowledged.get(i.code)
        if e is None or i.code not in ACKNOWLEDGEABLE:
            out.append(i)
            continue
        out.append(i.model_copy(update={
            "severity": Severity.INFO, "blocking": False,
            "message": f"{i.message} [checked and acknowledged by {e.editor}" + (f": {e.reason}]" if e.reason else "]"),
            "evidence": {**i.evidence, "acknowledged_by": e.editor, "acknowledged_at": e.edited_at.isoformat(),
                         "reason": e.reason}}))
    return out


# ---------------------------------------------------------------------------
# Canonical parsing of manual input
# ---------------------------------------------------------------------------

_NUM = re.compile(r"^-?\d+(\.\d+)?$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _bad(text: str, expected: str) -> Outcome[Any]:
    return Outcome(None, problems=(problem(ic.MANUAL_VALUE_INVALID, f"'{text}' is not {expected}", raw=text),))


def manual_number(text: str) -> Outcome[Decimal]:
    s = text.strip()
    if not _NUM.match(s):
        return _bad(s, "a number in the form 1234.5 (dot for decimals, no thousands separator)")
    try:
        return Outcome(Decimal(s), rule="manual:number")
    except InvalidOperation:  # pragma: no cover - the regex already guarantees a valid literal
        return _bad(s, "a number")


def manual_date(text: str) -> Outcome[date]:
    s = text.strip()
    if not _ISO.match(s):
        return _bad(s, "a date in the form YYYY-MM-DD")
    try:
        return Outcome(date.fromisoformat(s), rule="manual:date")
    except ValueError:
        return _bad(s, "a valid calendar date")


def manual_choice(text: str, entries: dict[str, Any], dictionary: str, case_sensitive: bool,
                  registry: UomRegistry | None = None) -> Outcome[str]:
    """A dictionary key (mapped as usual) or a canonical value already used by the dictionary, or for UOMs a code
    registered in master data. Values are compared exactly, keys with the dictionary's case rule."""
    s = " ".join(text.split())
    hit = lookup(s, entries, case_sensitive=case_sensitive, dictionary=dictionary)
    if hit.value is not None:
        return Outcome(hit.value, rule="manual:" + (hit.rule or dictionary), problems=hit.problems)
    values = {e if isinstance(e, str) else e.value for e in entries.values()}
    if s in values:
        return Outcome(s, rule=f"manual:{dictionary}Value")
    if registry is not None and s in registry.uoms:
        return Outcome(s, rule="manual:uomRegistry")
    known = "a dictionary entry or value" + (" or a registered UOM code" if registry is not None else "")
    return _bad(s, f"{known} for {dictionary}")


def manual_text(text: str) -> Outcome[str]:
    lines = [" ".join(ln.split()) for ln in text.splitlines() if ln.strip()]
    return Outcome("\n".join(lines) or None, rule="manual:text")


def parse_manual_line(field: str, text: str | None, profile: Profile, registry: UomRegistry | None) -> Outcome[Any]:
    if text is None or text.strip() == "":
        return Outcome(None, rule="manual:cleared")
    d = profile.dictionaries
    match field:
        case LineField.PRODUCT_CODE:
            out = transform_code(text, profile.normalization.product_code)
            return Outcome(out.value, rule="manual:" + (out.rule or "code"), problems=out.problems)
        case LineField.COLOUR:
            return manual_choice(text, dict(d.colour), "colour", d.case_sensitive)
        case LineField.SIZE:
            return manual_choice(text, dict(d.size), "size", d.case_sensitive)
        case LineField.UOM | LineField.PRICE_UOM:
            return manual_choice(text, dict(d.uom), "uom", d.case_sensitive, registry)
        case LineField.LINE_DELIVERY_DATE:
            return manual_date(text)
        case f if f in NUMERIC_LINE_FIELDS:
            return manual_number(text)
        case _:
            return manual_text(text)


def parse_manual_header(key: str, text: str | None, profile: Profile) -> Outcome[Any]:
    if text is None or text.strip() == "":
        return Outcome(None, rule="manual:cleared")
    rule = profile.header.get(key) or profile.extra_fields.get(key)  # type: ignore[call-overload]
    ftype = rule.type if rule else FieldType.STRING
    match ftype:
        case FieldType.DATE:
            return manual_date(text)
        case FieldType.DATE_OR_TERM:
            d = manual_date(text)
            if d.value is not None:
                return d
            return manual_choice(text, dict(profile.dictionaries.delivery_term), "deliveryTerm",
                                 profile.dictionaries.case_sensitive)
        case FieldType.DECIMAL:
            return manual_number(text)
        case FieldType.INTEGER:
            n = manual_number(text)
            if n.value is not None and n.value != n.value.to_integral():
                return _bad(text.strip(), "a whole number")
            return n
        case _:
            return manual_text(text)


# ---------------------------------------------------------------------------
# Reconciliation banner (§16.1)
# ---------------------------------------------------------------------------


class Reconciliation(_Model):
    check: str  # check type, e.g. "columnTotal"
    label: str
    status: Literal["ok", "mismatch", "notEvaluated"]
    detail: str
    lines: list[int] = Field(default_factory=list)  # lines with a problem


_CHECK_CODES: dict[type, tuple[str, ...]] = {
    RowArithmeticCheck: (ic.ROW_ARITHMETIC_MISMATCH,),
    ColumnTotalCheck: (ic.COLUMN_TOTAL_MISMATCH,),
    MatrixRowTotalCheck: (ic.MATRIX_ROW_TOTAL_MISMATCH,),
    PriceArithmeticCheck: (ic.PRICE_ARITHMETIC_MISMATCH,),
    LineCountCheck: (ic.LINE_COUNT_MISMATCH,),
    PackConsistencyCheck: (ic.PACK_CONSISTENCY_MISMATCH,),
    SkuMasterCheck: (ic.SKU_NOT_IN_MASTER, ic.SKU_COMPONENT_MISSING),
    SellableUomCheck: (ic.UOM_NOT_SELLABLE,),
}


def reconcile(order: Order, profile: Profile, issues: list[ValidationIssue] | None = None, *,
              has_master: bool = True) -> list[Reconciliation]:
    """One summary per configured check, derived from the validation result (no second implementation of the
    arithmetic): e.g. "sum of quantity 10200 = printed 10200", "row arithmetic 5/5 lines". Checks that need master
    data are "notEvaluated" without it (``has_master``)."""
    issues = order.issues if issues is None else issues
    n = len(order.lines)
    out: list[Reconciliation] = []
    for c in profile.validation.checks:
        codes = _CHECK_CODES.get(type(c), ())
        hits = [i for i in issues if i.code in codes]
        field = getattr(c, "field", None) or getattr(c, "result", None) or getattr(c, "printed_field", None)
        not_eval = [i for i in issues if i.code == ic.CHECK_NOT_EVALUATED
                    and (field is None or i.field == str(field))]
        lines = sorted({i.line_no for i in hits if i.line_no is not None}
                       | {x for i in hits for x in (i.evidence.get("lines") or [])})
        label = c.type
        if isinstance(c, ColumnTotalCheck):
            label = f"total {c.field}"
            if not_eval and not hits:
                out.append(Reconciliation(check=c.type, label=label, status="notEvaluated",
                                          detail=not_eval[0].message))
            elif hits:
                h = hits[0]
                out.append(Reconciliation(check=c.type, label=label, status="mismatch",
                                          detail=f"{h.evidence.get('actual')} / printed {h.evidence.get('expected')}"))
            else:
                printed = order.header.get(c.printed_total)
                out.append(Reconciliation(check=c.type, label=label, status="ok",
                                          detail=f"{printed.value if printed else '?'} / printed "
                                                 f"{printed.value if printed else '?'}"))
            continue
        if isinstance(c, LineCountCheck):
            cell = order.header.get("printedLineCount")
            if cell is None or cell.value is None:
                out.append(Reconciliation(check=c.type, label="line count", status="notEvaluated",
                                          detail="document states no line count"))
            else:
                out.append(Reconciliation(check=c.type, label="line count", status="mismatch" if hits else "ok",
                                          detail=f"{n} / printed {cell.value}"))
            continue
        if isinstance(c, (SellableUomCheck, PackConsistencyCheck)) and not has_master:
            out.append(Reconciliation(check=c.type, label="sellable UOM" if isinstance(c, SellableUomCheck)
                                      else "pack sizes", status="notEvaluated", detail="no master data loaded"))
            continue
        if isinstance(c, SkuMasterCheck):
            label = "SKU in master data"
            if not has_master or any(i.code == ic.CHECK_NOT_EVALUATED and i.field == "skuKey" for i in issues):
                out.append(Reconciliation(check=c.type, label=label, status="notEvaluated",
                                          detail="no master data loaded"))
                continue
        else:
            label = {"rowArithmetic": "row arithmetic", "matrixRowTotal": "row totals", "priceArithmetic":
                     "price × quantity", "packConsistency": "pack sizes", "sellableUom": "sellable UOM"}.get(
                c.type, c.type)
        if isinstance(c, SkuMasterCheck):
            # a line without a SKU key was not verified either (its components are reported as their own issues)
            lines = sorted(set(lines) | {ln.line_no for ln in order.lines if ln.sku_key is None})
        bad = len(lines) if lines else (1 if hits else 0)
        out.append(Reconciliation(check=c.type, label=label, status="mismatch" if bad else "ok",
                                  detail=f"{n - bad}/{n} lines" if n else "no lines", lines=lines))
    return out
