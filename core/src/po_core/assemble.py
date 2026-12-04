"""Normalize a RawOrder into an Order (§11, §12): every cell keeps raw + normalized + rule + problems.

This step never raises issues itself; it attaches Problems to cells. ``po_core.validation`` turns
those into ValidationIssues using the profile's policies.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal

from po_core import issue_codes as ic
from po_core.models import (
    Cell,
    DeliveryType,
    ExtractionMethod,
    Order,
    OrderHeader,
    OrderLine,
    Provenance,
    RawCell,
    RawLine,
    RawOrder,
    Severity,
    ValidationIssue,
)
from po_core.normalize import (
    NumberFormat,
    Outcome,
    compose_sku,
    lookup,
    parse_date,
    parse_date_or_term,
    parse_number,
    transform_code,
)
from po_core.normalize.outcome import problem
from po_core.profiles.model import (
    NUMERIC_LINE_FIELDS,
    FieldType,
    HeaderFieldRule,
    LineField,
    Profile,
    UomSource,
)
from po_core.uom.convert import Converter, fraction_to_decimal
from po_core.uom.masterdata import MasterData

_DERIVED = Provenance(method=ExtractionMethod.DERIVED)
_MANUAL = Provenance(method=ExtractionMethod.MANUAL)
_LLM = Provenance(method=ExtractionMethod.LLM)


def _cell(rc: RawCell | None, out: Outcome) -> Cell:
    return Cell(
        raw=None if rc is None else rc.raw,
        value=out.value,
        rule=out.rule,
        problems=list(out.problems),
        provenance=None if rc is None else rc.provenance,
    )


def _n(raw: str | None) -> str | None:
    """Parsing input: NFKC (full-width digits/colons -> ASCII). Cell.raw keeps the original text."""
    return None if raw is None else unicodedata.normalize("NFKC", raw)


def _text(raw: str | None) -> Outcome[str]:
    if raw is None or raw.strip() == "":
        return Outcome(None)
    lines = [" ".join(ln.split()) for ln in raw.splitlines() if ln.strip()]
    return Outcome("\n".join(lines), rule="text:collapseWhitespace")


class Assembler:
    def __init__(self, profile: Profile, converter: Converter | None):
        self.p = profile
        self.conv = converter
        n = profile.normalization
        self.numfmt = NumberFormat(
            decimal_separator=n.decimal_separator,
            thousands_separator=n.thousands_separator,
            strip_symbols=tuple(n.strip_symbols),
            strip_insignificant=n.strip_insignificant_decimals,
        )

    # -- header --------------------------------------------------------------------------------

    def _header_rule(self, key: str) -> HeaderFieldRule | None:
        return self.p.header.get(key) or self.p.extra_fields.get(key)  # type: ignore[call-overload]

    def header(self, raw: dict[str, RawCell], edits: dict | None = None) -> OrderHeader:
        h = self._header(raw)
        for key, ce in (edits or {}).items():
            from po_core.review import parse_manual_header

            old = h.cells.get(key)
            if ce.edit.source == "llm":  # document text: the profile's rules normalize it, as for extraction
                one = self._header({key: RawCell(raw=ce.raw, provenance=ce.provenance or _LLM)})
                h.cells[key] = self._llm_cell(old, ce, one.cells[key])
                if key == "delivery":
                    h.delivery_term = one.delivery_term
                continue
            out = parse_manual_header(key, ce.raw, self.p)
            h.cells[key] = self._edited(old, ce, out)
            if key == "delivery" and isinstance(out.value, str):
                h.delivery_term = out.value
            elif key == "delivery":
                h.delivery_term = None
        return h

    @staticmethod
    def _llm_cell(old: Cell | None, ce, cell: Cell) -> Cell:
        edit = ce.edit.model_copy(update={"original_raw": None if old is None else old.raw,
                                          "original_value": None if old is None else old.value})
        return cell.model_copy(update={"edit": edit})

    @staticmethod
    def _edited(old: Cell | None, ce, out: Outcome) -> Cell:
        """A reviewer-edited cell keeps the original evidence location and the original raw/value (§17.1)."""
        edit = ce.edit.model_copy(update={"original_raw": None if old is None else old.raw,
                                          "original_value": None if old is None else old.value})
        prov = old.provenance if old is not None and old.provenance is not None else _MANUAL
        return Cell(raw=ce.raw, value=out.value, rule=out.rule, problems=list(out.problems), provenance=prov,
                    edit=edit)

    def _header(self, raw: dict[str, RawCell]) -> OrderHeader:
        h = OrderHeader()
        n = self.p.normalization
        for key, rc in raw.items():
            rule = self._header_rule(key)
            ftype = rule.type if rule else FieldType.STRING
            formats = (rule.formats if rule and rule.formats else None) or n.date_formats
            yy = (rule.two_digit_year if rule else None) or n.two_digit_year
            match ftype:
                case FieldType.DATE:
                    h.cells[key] = _cell(rc, parse_date(_n(rc.raw), formats, yy))
                case FieldType.DATE_OR_TERM:
                    out = parse_date_or_term(_n(rc.raw), formats, yy, self.p.dictionaries.delivery_term,
                                             self.p.dictionaries.case_sensitive)
                    dot = out.value
                    value = None if dot is None else (dot.date or dot.term_code or dot.term)
                    h.cells[key] = Cell(raw=rc.raw, value=value, rule=out.rule, problems=list(out.problems),
                                        provenance=rc.provenance)
                    if key == "delivery":
                        h.delivery_term = None if dot is None else dot.term
                        if rule and rule.delivery_type:
                            h.delivery_type = DeliveryType(rule.delivery_type)
                case FieldType.DECIMAL | FieldType.INTEGER:
                    out = parse_number(_n(rc.raw), self.numfmt)
                    if ftype == FieldType.INTEGER and out.value is not None and out.value != out.value.to_integral():
                        out = Outcome(None, problems=(problem(ic.NUMBER_PARSE_ERROR,
                                                              f"'{rc.raw}' is not an integer", raw=rc.raw),))
                    h.cells[key] = _cell(rc, out)
                case _:
                    h.cells[key] = _cell(rc, _text(_n(rc.raw)))
        return h

    # -- lines ---------------------------------------------------------------------------------

    def _line_cell(self, field: str, rc: RawCell) -> Cell:
        d = self.p.dictionaries
        cs = d.case_sensitive
        match field:
            case LineField.PRODUCT_CODE:
                return _cell(rc, transform_code(_n(rc.raw), self.p.normalization.product_code))
            case LineField.COLOUR:
                return _cell(rc, lookup(_n(rc.raw), d.colour, case_sensitive=cs, dictionary="colour"))
            case LineField.SIZE:
                return _cell(rc, lookup(_n(rc.raw), d.size, case_sensitive=cs, dictionary="size"))
            case LineField.UOM | LineField.PRICE_UOM:
                return _cell(rc, lookup(_n(rc.raw), d.uom, case_sensitive=cs, dictionary="uom"))
            case LineField.LINE_DELIVERY_DATE:
                n = self.p.normalization
                return _cell(rc, parse_date(_n(rc.raw), n.date_formats, n.two_digit_year))
            case f if f in NUMERIC_LINE_FIELDS:
                return _cell(rc, parse_number(_n(rc.raw), self.numfmt))
            case _:
                return _cell(rc, _text(_n(rc.raw)))

    _EMBEDDED = re.compile(r"^\s*([-(]?[\d.,' ]*\d\)?)\s*([^\d\s].*?)\s*$")

    def _split_embedded(self, rc: RawCell) -> tuple[RawCell, RawCell] | None:
        """'600 CTN' -> ('600', 'CTN'). Both halves keep the original cell's provenance."""
        if rc.raw is None:
            return None
        m = self._EMBEDDED.match(rc.raw)
        if not m:
            return None
        return RawCell(raw=m.group(1), provenance=rc.provenance), RawCell(raw=m.group(2), provenance=rc.provenance)

    def line(self, line_no: int, raw: RawLine, key: str | None = None, edits: dict | None = None) -> OrderLine:
        ln = OrderLine(line_no=line_no, key=key, source_row=raw.source_row, product_group_id=raw.product_group_id)
        for field, rc in raw.cells.items():
            if field in (LineField.IGNORE, LineField.QUANTITY_WITH_UOM):
                continue
            ln.cells[field] = self._line_cell(field, rc)

        self._resolve_uom(ln, raw)

        if edits:
            from po_core.review import parse_manual_line

            registry = None if self.conv is None else self.conv.registry
            for field, ce in edits.items():
                old = ln.cells.get(field)
                if ce.edit.source == "llm":
                    rc = RawCell(raw=ce.raw, provenance=ce.provenance or _LLM)
                    ln.cells[field] = self._llm_cell(old, ce, self._line_cell(field, rc))
                    continue
                ln.cells[field] = self._edited(old, ce, parse_manual_line(field, ce.raw, self.p, registry))

        # SKU key (§14.2): derived from normalized values; fields stay separate.
        sku = compose_sku(self.p.sku_rule.template, {
            "productCode": ln.value(LineField.PRODUCT_CODE),
            "productType": ln.value(LineField.PRODUCT_TYPE),
            "colour": ln.value(LineField.COLOUR),
            "size": ln.value(LineField.SIZE),
        })
        ln.sku_key = sku.value

        q = ln.value(LineField.QUANTITY)
        ln.ordered_quantity = q if isinstance(q, Decimal) else None
        u = ln.value(LineField.UOM)
        ln.ordered_uom = u if isinstance(u, str) else None
        self._base(ln)
        return ln

    def _resolve_uom(self, ln: OrderLine, raw: RawLine) -> None:
        """UOM source precedence (§12.4): column -> embedded in quantity -> customer default.
        (Header-level statement is not implemented yet: no profile field defines it.)

        A source counts as found once it yields *any* raw UOM text, even an unknown one. An
        unknown UOM is flagged; it is never replaced by a lower-precedence source."""
        for source in self.p.uom_source:
            existing = ln.cells.get(LineField.UOM)
            if existing is not None and (not existing.is_empty or existing.value is not None):
                return
            if source == UomSource.EMBEDDED_IN_QUANTITY:
                rc = raw.cells.get(LineField.QUANTITY_WITH_UOM)
                parts = self._split_embedded(rc) if rc else None
                if parts:
                    ln.cells[LineField.QUANTITY] = self._line_cell(LineField.QUANTITY, parts[0])
                    ln.cells[LineField.UOM] = self._line_cell(LineField.UOM, parts[1])
            elif source == UomSource.CUSTOMER_DEFAULT and self.p.default_uom:
                ln.cells[LineField.UOM] = Cell(raw=None, value=self.p.default_uom,
                                               rule="uomSource:customerDefault", provenance=_DERIVED)

    def _base(self, ln: OrderLine) -> None:
        if self.conv is None or ln.ordered_quantity is None or ln.ordered_uom is None:
            return
        items = [k for k in (ln.value(LineField.PRODUCT_CODE), ln.sku_key) if k]
        res = self.conv.to_base(ln.ordered_quantity, ln.ordered_uom, items)
        problems = list(res.problems)
        value = None
        if res.value is not None:
            value = fraction_to_decimal(res.value.value)
            if value is None:
                problems.append(problem(ic.NON_TERMINATING_DECIMAL, "base quantity has no exact decimal form"))
            else:
                ln.base_quantity = value
                ln.base_uom = res.value.trace.to_uom
                ln.base_conversion = res.value.trace
        ln.cells["baseQuantity"] = Cell(raw=None, value=value, rule=res.rule, problems=problems,
                                        provenance=_DERIVED)


def _keyed_lines(raw: RawOrder, corrections) -> list[tuple[str, RawLine]]:
    lines = [(f"r{i}", rl) for i, rl in enumerate(raw.lines, start=1)]
    if corrections is None:
        return lines
    for added in corrections.added:
        pos = len(lines)
        if added.after is not None:
            idx = next((i for i, (k, _) in enumerate(lines) if k == added.after), None)
            pos = len(lines) if idx is None else idx + 1
        lines.insert(pos, (added.key, RawLine()))
    return [(k, rl) for k, rl in lines if k not in corrections.deleted]


def assemble(raw: RawOrder, profile: Profile, converter: Converter | None, corrections=None) -> Order:
    """``corrections`` (``po_core.review.Corrections``) are applied on top of the raw extraction; see
    ``po_core.review`` for how manual input is parsed."""
    a = Assembler(profile, converter)
    header = a.header(raw.header, corrections.header if corrections else None)
    if raw.delivery_type is not None:  # a value prefix such as "ETD" wins over the profile default
        header.delivery_type = raw.delivery_type
    lines = [a.line(i, rl, key, corrections.lines.get(key) if corrections else None)
             for i, (key, rl) in enumerate(_keyed_lines(raw, corrections), start=1)]
    issues = list(raw.extraction_issues) + _llm_issues(header, lines, corrections)
    return Order(
        customer_code=profile.customer_code,
        profile_version=profile.profile_version,
        profile_status=str(profile.status),
        document_hash=raw.document_hash,
        header=header,
        product_groups=list(raw.product_groups),
        lines=lines,
        comments=[Cell(raw=c.raw, value=c.raw, provenance=c.provenance) for c in raw.comments],
        extraction_issues=issues if not (corrections and corrections.acknowledged)
        else _ack(issues, corrections.acknowledged),
    )


def _llm_issues(header: OrderHeader, lines: list[OrderLine], corrections) -> list[ValidationIssue]:
    """§10.2: every LLM-sourced value is flagged for review; a proposal that disagreed with the document's own
    signals (printed totals, row count) blocks approval until a reviewer has checked it."""
    if corrections is None or not corrections.llm:
        return []
    out = []
    for applied in corrections.llm:
        if applied.disagreements:
            out.append(ValidationIssue(
                code=ic.LLM_RECONCILIATION, severity=Severity.ERROR, blocking=True,
                message=f"LLM proposal #{applied.job_id} disagrees with the document: "
                        + "; ".join(applied.disagreements),
                evidence={"job_id": applied.job_id, "disagreements": applied.disagreements}))
    hf = sorted(k for k, c in header.cells.items() if c.edit is not None and c.edit.source == "llm")
    if hf:
        out.append(ValidationIssue(code=ic.LLM_PROPOSED_VALUE, severity=Severity.WARNING, blocking=False,
                                   message=f"header {', '.join(hf)} taken from an LLM proposal",
                                   field=hf[0], evidence={"fields": hf}))
    for ln in lines:
        lf = sorted(k for k, c in ln.cells.items() if c.edit is not None and c.edit.source == "llm")
        if lf:
            out.append(ValidationIssue(code=ic.LLM_PROPOSED_VALUE, severity=Severity.WARNING, blocking=False,
                                       message=f"{', '.join(lf)} taken from an LLM proposal", line_no=ln.line_no,
                                       field=lf[0], evidence={"fields": lf}))
    return out


def converter_for(profile: Profile, master: MasterData | None, as_of: date | None = None) -> Converter | None:
    return None if master is None else Converter(master, profile.customer_code, as_of)


def _ack(issues, acknowledged):
    from po_core.review import acknowledge

    return acknowledge(issues, acknowledged)
