"""Validation engine (§13). Deterministic, profile-configured, never fixes data.

Three sources of issues:
1. Cell problems from normalization/conversion, mapped through profile policies.
2. Built-in header and line checks (required fields, duplicates, zero qty/price, evidence).
3. Configured checks from the allowlisted set in ``profile.validation.checks``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from po_core import issue_codes as ic
from po_core.models import Cell, ExtractionMethod, Order, OrderLine, Problem, Severity, ValidationIssue
from po_core.profiles.model import (
    ColumnTotalCheck,
    LineCountCheck,
    LineField,
    MatrixRowTotalCheck,
    PackConsistencyCheck,
    PriceArithmeticCheck,
    Profile,
    ProfileStatus,
    RowArithmeticCheck,
    SellableUomCheck,
    SkuMasterCheck,
)
from po_core.uom.convert import Converter
from po_core.uom.masterdata import MasterData


@dataclass
class ValidationContext:
    profile: Profile
    master: MasterData | None = None
    converter: Converter | None = None
    test_mode: bool = False
    existing_po_numbers: frozenset[str] = frozenset()  # same customer, other documents
    existing_hashes: frozenset[str] = frozenset()
    require_evidence: bool = True


@dataclass
class _Issues:
    items: list[ValidationIssue] = field(default_factory=list)

    def add(self, code: str, severity: Severity, blocking: bool, message: str, *, field: str | None = None,
            line_no: int | None = None, action: str | None = None, **evidence: Any) -> None:
        self.items.append(ValidationIssue(code=code, severity=severity, blocking=blocking, message=message,
                                          field=field, line_no=line_no, evidence=_jsonable(evidence),
                                          recommended_action=action))


def _jsonable(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, Decimal | Fraction):
            out[k] = str(v)
        elif isinstance(v, list | tuple):
            out[k] = [str(x) if isinstance(x, Decimal | Fraction) else x for x in v]
        else:
            out[k] = v
    return out


ERR, WARN, INFO = Severity.ERROR, Severity.WARNING, Severity.INFO


def _level(policy: str) -> tuple[Severity, bool] | None:
    """Map an enumerated policy value to (severity, blocking); None = no issue."""
    return {
        "block": (ERR, True),
        "warn": (WARN, False),
        "flag": (WARN, False),
        "drop": (INFO, False),
        "allow": None,
        "keep": None,
    }[policy]


# ---------------------------------------------------------------------------
# 1. Cell problems -> issues
# ---------------------------------------------------------------------------

_ACTIONS = {
    ic.UNKNOWN_DICTIONARY_VALUE: "Correct the value, or propose a dictionary entry for the profile",
    ic.DICTIONARY_ENTRY_UNCONFIRMED: "Confirm the mapping with the business, then mark it confirmed in the profile",
    ic.DELIVERY_NOT_A_DATE: "Confirm the delivery requirement with the customer or planner",
    ic.DATE_AMBIGUOUS: "Check the document and enter the correct date",
    ic.NO_CONVERSION_PATH: "Add the pack level to master data, or correct the UOM",
    ic.CONVERSION_INCONSISTENT: "Fix the conflicting pack levels in master data",
    ic.MANUAL_VALUE_INVALID: "Enter the value in the form shown (numbers 1234.5, dates YYYY-MM-DD)",
    ic.LLM_PROPOSED_VALUE: "Check the value against the document; correct it if needed",
    ic.LLM_RECONCILIATION: "Compare the lines with the document; fix or add lines, then acknowledge with a reason",
}


def _problem_level(p: Problem, profile: Profile) -> tuple[Severity, bool] | None:
    pol = profile.policies
    if p.code == ic.UNKNOWN_DICTIONARY_VALUE:
        return _level(pol.unknown_dictionary_value)
    if p.code == ic.DELIVERY_NOT_A_DATE:
        return _level(pol.non_date_delivery_term)
    if p.code in (ic.DICTIONARY_ENTRY_UNCONFIRMED, ic.SKU_COMPONENT_MISSING):
        return WARN, False
    return ERR, True  # parse errors, ambiguous/invalid dates, conversion failures


def _cell_problem_issues(order: Order, profile: Profile, out: _Issues) -> None:
    for key, cell in order.header.cells.items():
        for p in cell.problems:
            lvl = _problem_level(p, profile)
            if lvl:
                out.add(p.code, *lvl, p.detail, field=key, action=_ACTIONS.get(p.code), **p.data)
    for ln in order.lines:
        for key, cell in ln.cells.items():
            for p in cell.problems:
                lvl = _problem_level(p, profile)
                if lvl:
                    out.add(p.code, *lvl, p.detail, field=key, line_no=ln.line_no,
                            action=_ACTIONS.get(p.code), **p.data)


# ---------------------------------------------------------------------------
# 2. Built-in checks
# ---------------------------------------------------------------------------


def _missing(cell: Cell | None) -> bool:
    return cell is None or (cell.is_empty and cell.value is None)


def _header_checks(order: Order, ctx: ValidationContext, out: _Issues) -> None:
    p = ctx.profile
    for key, rule in [*p.header.items(), *p.extra_fields.items()]:
        if rule.required and _missing(order.header.get(key)):
            out.add(ic.REQUIRED_FIELD_MISSING, ERR, True, f"required header field '{key}' not found", field=key,
                    action="Locate the value on the document (teach-by-click) or enter it")

    po = order.header.get("poNumber")
    if po is not None and po.value in ctx.existing_po_numbers:
        out.add(ic.DUPLICATE_PO_NUMBER, ERR, True, f"PO number {po.value} already exists for {order.customer_code}",
                field="poNumber", action="Check whether this is a duplicate or a revised PO")
    if order.document_hash and order.document_hash in ctx.existing_hashes:
        out.add(ic.DUPLICATE_DOCUMENT, ERR, True, "an identical file has already been processed",
                action="Reject as duplicate unless intentionally reprocessed")
    if p.status != ProfileStatus.APPROVED and not ctx.test_mode:
        out.add(ic.PROFILE_NOT_APPROVED, ERR, True,
                f"profile {p.customer_code} v{p.profile_version} is '{p.status}', not approved",
                action="Use an approved profile version or run in test mode")


def _line_checks(order: Order, ctx: ValidationContext, out: _Issues) -> None:
    p = ctx.profile
    for ln in order.lines:
        for f in p.validation.required_line_fields:
            if _missing(ln.get(f)):
                out.add(ic.REQUIRED_LINE_FIELD_MISSING, ERR, True, f"line {ln.line_no}: '{f}' is missing",
                        field=str(f), line_no=ln.line_no)
        if ln.ordered_quantity is not None and ln.ordered_quantity == 0:
            lvl = _level(p.policies.zero_quantity)
            if lvl:
                out.add(ic.ZERO_QUANTITY, *lvl, f"line {ln.line_no}: quantity is zero", field="quantity",
                        line_no=ln.line_no, policy=p.policies.zero_quantity)
        price = ln.value(LineField.UNIT_PRICE)
        if isinstance(price, Decimal) and price == 0:
            lvl = _level(p.policies.zero_price)
            if lvl:
                out.add(ic.ZERO_PRICE, *lvl, f"line {ln.line_no}: unit price is zero", field="unitPrice",
                        line_no=ln.line_no, policy=p.policies.zero_price)
        if ctx.require_evidence:
            for key, cell in ln.cells.items():
                if not cell.is_empty and cell.edit is None and (cell.provenance is None or (
                        cell.provenance.method not in (ExtractionMethod.DERIVED, ExtractionMethod.MANUAL)
                        and cell.provenance.page is None)):
                    out.add(ic.MISSING_EVIDENCE, WARN, False, f"line {ln.line_no}: '{key}' has no source evidence",
                            field=key, line_no=ln.line_no)

    lvl = _level(p.policies.duplicate_sku_on_po)
    if lvl:
        counts = Counter(ln.sku_key for ln in order.lines if ln.sku_key)
        for sku, n in counts.items():
            if n > 1:
                lines = [ln.line_no for ln in order.lines if ln.sku_key == sku]
                out.add(ic.DUPLICATE_SKU_ON_PO, *lvl, f"SKU {sku} appears on {n} lines {lines}", field="skuKey",
                        lines=lines)


# ---------------------------------------------------------------------------
# 3. Configured checks (allowlisted types only)
# ---------------------------------------------------------------------------


def _dec(ln: OrderLine, f: str) -> Decimal | None:
    v = ln.value(f)
    return v if isinstance(v, Decimal) else None


def _sev(blocking: bool) -> tuple[Severity, bool]:
    return (ERR, True) if blocking else (WARN, False)


def _check_row_arithmetic(c: RowArithmeticCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    terms = " × ".join([*map(str, c.factors), *([str(c.constant)] if c.constant is not None else [])])
    for ln in order.lines:
        vals = [_dec(ln, f) for f in c.factors]
        r = _dec(ln, c.result)
        if r is None or any(v is None for v in vals):
            continue  # missing/unparseable values are reported by their own issues
        expected = c.constant if c.constant is not None else Decimal(1)
        for v in vals:
            expected *= v  # type: ignore[operator]
        if expected != r:
            out.add(ic.ROW_ARITHMETIC_MISMATCH, *_sev(c.blocking),
                    f"line {ln.line_no}: {terms} = {expected}, but {c.result} = {r}",
                    field=str(c.result), line_no=ln.line_no,
                    action="Check that the columns are mapped correctly (e.g. carton count read as quantity)",
                    expected=expected, actual=r)


def _check_column_total(c: ColumnTotalCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    printed_cell = order.header.get(c.printed_total)
    printed = printed_cell.value if printed_cell else None
    if not isinstance(printed, Decimal):
        out.add(ic.CHECK_NOT_EVALUATED, INFO, False,
                f"column total for '{c.field}' not checked: printed total '{c.printed_total}' not available",
                field=str(c.field))
        return
    if c.compare_in == "asWritten":
        values = [_dec(ln, c.field) for ln in order.lines]
        if c.blank_as_zero:
            values = [Decimal(0) if v is None and _missing(ln.get(c.field)) else v
                      for ln, v in zip(order.lines, values, strict=True)]
        unit = None
    else:
        values = [ln.base_quantity for ln in order.lines]
        units = {ln.base_uom for ln in order.lines}
        unit = next(iter(units)) if len(units) == 1 else None
    missing = [ln.line_no for ln, v in zip(order.lines, values, strict=True) if v is None]
    total = sum((v for v in values if v is not None), Decimal(0))
    if missing:
        out.add(ic.CHECK_NOT_EVALUATED, WARN, False,
                f"column total for '{c.field}' incomplete: lines {missing} have no value (sum of others {total})",
                field=str(c.field), lines=missing)
        return
    if total != printed:
        out.add(ic.COLUMN_TOTAL_MISMATCH, *_sev(c.blocking),
                f"sum of '{c.field}' = {total}{' ' + unit if unit else ''}, printed total = {printed}",
                field=str(c.field), action="Find the missing, extra or misread line",
                expected=printed, actual=total)


def _check_matrix_row_total(c: MatrixRowTotalCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    groups: dict[int, list[OrderLine]] = defaultdict(list)
    for ln in order.lines:
        if ln.source_row is not None:
            groups[ln.source_row].append(ln)
    for row, lines in groups.items():
        printed = next((v for ln in lines if (v := _dec(ln, LineField.ROW_TOTAL)) is not None), None)
        qtys = [ln.ordered_quantity for ln in lines]
        if printed is None or any(q is None for q in qtys):
            continue
        total = sum(qtys, Decimal(0))  # type: ignore[arg-type]
        if total != printed:
            out.add(ic.MATRIX_ROW_TOTAL_MISMATCH, *_sev(c.blocking),
                    f"source row {row}: size cells sum to {total}, printed row total {printed}",
                    lines=[ln.line_no for ln in lines], expected=printed, actual=total)


def _check_price(c: PriceArithmeticCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    for ln in order.lines:
        qty, price, amount = ln.ordered_quantity, _dec(ln, LineField.UNIT_PRICE), _dec(ln, LineField.AMOUNT)
        if qty is None or price is None or amount is None or ln.ordered_uom is None:
            continue
        price_uom = ln.value(LineField.PRICE_UOM) or ln.ordered_uom
        q = Fraction(qty)
        if price_uom != ln.ordered_uom:
            if ctx.converter is None:
                continue
            items = [k for k in (ln.value(LineField.PRODUCT_CODE), ln.sku_key) if k]
            conv = ctx.converter.convert(qty, ln.ordered_uom, price_uom, items)
            if conv.value is None:
                continue  # conversion problems are reported elsewhere
            q = conv.value.value
        exact = q * Fraction(price)
        expected = (Decimal(exact.numerator) / Decimal(exact.denominator)).quantize(
            Decimal(1).scaleb(amount.as_tuple().exponent), rounding=ROUND_HALF_UP)
        if expected != amount:
            out.add(ic.PRICE_ARITHMETIC_MISMATCH, *_sev(c.blocking),
                    f"line {ln.line_no}: quantity × price = {expected}, printed amount {amount}",
                    line_no=ln.line_no, field="amount", expected=expected, actual=amount)


def _check_line_count(c: LineCountCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    cell = order.header.get("printedLineCount")
    if cell is None or not isinstance(cell.value, Decimal):
        return
    if cell.value != len(order.lines):
        out.add(ic.LINE_COUNT_MISMATCH, *_sev(c.blocking),
                f"{len(order.lines)} lines extracted, document states {cell.value}",
                expected=cell.value, actual=len(order.lines))


def _check_pack(c: PackConsistencyCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    if ctx.converter is None:
        return
    for ln in order.lines:
        printed = _dec(ln, c.printed_field)
        if printed is None or ln.ordered_uom is None:
            continue
        items = [k for k in (ln.value(LineField.PRODUCT_CODE), ln.sku_key) if k]
        f = ctx.converter.factor(c.pack_uom, ln.ordered_uom, items)
        if f.value is None:
            out.add(ic.PACK_CONSISTENCY_MISMATCH, *_sev(c.blocking),
                    f"line {ln.line_no}: cannot verify printed pack of {printed} {ln.ordered_uom}/{c.pack_uom}: "
                    + "; ".join(p.detail for p in f.problems),
                    line_no=ln.line_no, field=str(c.printed_field))
            continue
        if Fraction(printed) != f.value.factor:
            src = ", ".join(s.source for s in f.value.trace.steps)
            out.add(ic.PACK_CONSISTENCY_MISMATCH, *_sev(c.blocking),
                    f"line {ln.line_no}: document says {printed} {ln.ordered_uom} per {c.pack_uom}, "
                    f"master data says {f.value.trace.result} ({src})",
                    line_no=ln.line_no, field=str(c.printed_field),
                    action="If the document is right, ask the master-data owner for a customer pack override",
                    expected=f.value.trace.result, actual=printed)


def _ocr_line(ln: OrderLine) -> bool:
    return any(c.provenance is not None and c.provenance.method == ExtractionMethod.OCR for c in ln.cells.values())


def _ocr_sku_checks(order: Order, ctx: ValidationContext, out: _Issues) -> None:
    """Built-in: SKUs on OCR-read lines must be verified against master data (policy ``ocrSkuMaster``).

    Runs whether or not the profile configures a ``skuMaster`` check, because OCR character confusions
    (I/1, O/0, S/5) can produce a plausible code that every arithmetic check accepts.
    """
    policy = ctx.profile.policies.ocr_sku_master
    lvl = _level(policy)
    ocr = [ln for ln in order.lines if _ocr_line(ln)]
    if not ocr or lvl is None:
        return
    act = "Load the product master, then check each OCR-read code against the page image"
    if ctx.master is None:
        out.add(ic.OCR_SKU_NOT_VERIFIED, *lvl,
                f"{len(ocr)} line(s) read by OCR, but no master data is loaded to verify their SKUs",
                action=act, lines=[ln.line_no for ln in ocr], policy=policy)
        return
    for ln in ocr:
        if ln.sku_key is None:
            out.add(ic.OCR_SKU_NOT_VERIFIED, *lvl, f"line {ln.line_no}: read by OCR and no SKU could be composed",
                    line_no=ln.line_no, field="skuKey", action=act, policy=policy)
        elif ln.sku_key not in ctx.master.variants:
            out.add(ic.OCR_SKU_NOT_VERIFIED, *lvl,
                    f"line {ln.line_no}: read by OCR and SKU {ln.sku_key} is not in the product master",
                    line_no=ln.line_no, field="skuKey", sku=ln.sku_key, policy=policy,
                    action="Compare the code with the page image (OCR may confuse I/1, O/0, S/5), then correct it")


def _check_sku(c: SkuMasterCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    if ctx.master is None:
        out.add(ic.CHECK_NOT_EVALUATED, WARN, False, "SKU master check skipped: no master data loaded",
                field="skuKey")
        return
    for ln in order.lines:
        if ln.sku_key is None:
            continue  # component problems already reported
        if _ocr_line(ln) and ctx.profile.policies.ocr_sku_master == "block":
            continue  # reported by _ocr_sku_checks
        if ln.sku_key not in ctx.master.variants:
            out.add(ic.SKU_NOT_IN_MASTER, *_sev(c.blocking),
                    f"line {ln.line_no}: SKU {ln.sku_key} not in product master",
                    line_no=ln.line_no, field="skuKey", sku=ln.sku_key,
                    action="Correct product/colour/size, or add the variant to master data")


def _check_sellable(c: SellableUomCheck, order: Order, ctx: ValidationContext, out: _Issues) -> None:
    if ctx.master is None:
        return
    for ln in order.lines:
        v = ctx.master.variants.get(ln.sku_key or "")
        if v is None or ln.ordered_uom is None or not v.sellable_uoms:
            continue
        if ln.ordered_uom not in v.sellable_uoms:
            out.add(ic.UOM_NOT_SELLABLE, *_sev(c.blocking),
                    f"line {ln.line_no}: {ln.ordered_uom} is not a sellable UOM for {ln.sku_key} "
                    f"(allowed: {', '.join(v.sellable_uoms)})", line_no=ln.line_no, field="uom")


_CHECKS: dict[type, Callable[[Any, Order, ValidationContext, _Issues], None]] = {
    RowArithmeticCheck: _check_row_arithmetic,
    ColumnTotalCheck: _check_column_total,
    MatrixRowTotalCheck: _check_matrix_row_total,
    PriceArithmeticCheck: _check_price,
    LineCountCheck: _check_line_count,
    PackConsistencyCheck: _check_pack,
    SkuMasterCheck: _check_sku,
    SellableUomCheck: _check_sellable,
}


def validate(order: Order, ctx: ValidationContext) -> list[ValidationIssue]:
    out = _Issues()
    out.items.extend(order.extraction_issues)
    _cell_problem_issues(order, ctx.profile, out)
    _header_checks(order, ctx, out)
    _line_checks(order, ctx, out)
    _ocr_sku_checks(order, ctx, out)
    for check in ctx.profile.validation.checks:
        _CHECKS[type(check)](check, order, ctx, out)
    return out.items


def blocking(issues: Iterable[ValidationIssue]) -> list[ValidationIssue]:
    return [i for i in issues if i.blocking]
