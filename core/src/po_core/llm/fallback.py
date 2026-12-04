"""LLM fallback proposals (§10.2): when the profile's rules fail, ask the local model to read one page.

The answer is a *proposal*: document text only, checked against the page's words (values not printed are dropped),
then reconciled with deterministic signals (printed total quantity, printed line count, rows the parser found).
Applying it is a reviewer action; the profile's own rules normalize the text, every value is flagged as
LLM-sourced, and any disagreement blocks approval until a reviewer has checked it.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from po_core.documents.model import ParsedDocument
from po_core.llm.client import GUARD, LLMClient, untrusted_block
from po_core.llm.evidence import DocumentText
from po_core.models import BBox, Cell, EditInfo, ExtractionMethod, Order, Provenance, RawOrder
from po_core.normalize import parse_number
from po_core.profiles.model import LineField, Profile
from po_core.review import AddedLine, CellEdit, Corrections, LlmApplied

ASKED_LINE_FIELDS = ("productCode", "description", "colour", "size", "quantity", "uom", "unitPrice", "amount")
MAX_ROWS = 150
MAX_LINES = 200

SYSTEM = GUARD + (
    " Task: read ONE page of a purchase order. 'header': the value printed for each listed header field (without "
    "its label). 'lines': one entry per ordered item, top to bottom; if sizes are printed as columns, one entry per "
    "size with a quantity. Leave out total rows, charges, notes and repeated table headings."
)


def fields_for(profile: Profile) -> tuple[list[str], list[str]]:
    header = [str(k) for k in profile.header] or ["poNumber", "poDate"]
    mapped = {str(f) for f in profile.line_table.columns.values()}  # a default unit is not asked for
    mapped |= {str(f) for f in profile.validation.required_line_fields if f != LineField.UOM}
    if profile.line_table.size_columns:
        mapped.add("size")
    lines = [f for f in ASKED_LINE_FIELDS if f in mapped or f in ("productCode", "quantity")]
    return header, lines


def schema_for(header: list[str], lines: list[str]) -> dict[str, Any]:
    val = {"type": ["string", "null"], "maxLength": 200}
    return {"type": "object", "additionalProperties": False, "required": ["header", "lines"], "properties": {
        "header": {"type": "object", "additionalProperties": False, "required": header,
                   "properties": {f: val for f in header}},
        "lines": {"type": "array", "maxItems": MAX_LINES, "items": {
            "type": "object", "additionalProperties": False, "required": lines,
            "properties": {f: val for f in lines}}}}}


class ProposedValue(BaseModel):
    raw: str
    page: int | None = None
    bbox: BBox | None = None


class Check(BaseModel):
    check: str
    status: str  # ok | mismatch | notEvaluated
    detail: str


class Proposal(BaseModel):
    page: int
    model: str
    header: dict[str, ProposedValue | None] = Field(default_factory=dict)
    lines: list[dict[str, ProposedValue | None]] = Field(default_factory=list)
    dropped: list[dict[str, str]] = Field(default_factory=list)  # values not printed (on the line's row)
    reconciliation: list[Check] = Field(default_factory=list)
    disagreements: list[str] = Field(default_factory=list)
    truncated: bool = False


def propose(client: LLMClient, doc: ParsedDocument, page: int, profile: Profile,
            deterministic: Order | None = None) -> Proposal:
    text = DocumentText(doc, [page])
    if not text.rows:
        raise ValueError(f"page {page} has no text (a scanned page needs OCR first)")
    hf, lf = fields_for(profile)
    block, truncated = untrusted_block(text.numbered(MAX_ROWS))
    user = (f"Header fields: {', '.join(hf)}.\nLine fields: {', '.join(lf)}.\n"
            f"Page {page} of the document, one printed row per line:\n{block}")
    answer = client.chat_json(SYSTEM, user, schema_for(hf, lf))
    prop = Proposal(page=page, model=client.model, truncated=truncated or len(text.rows) > MAX_ROWS)

    def checked(where: str, field: str, v: str | None, near: int | None = None) -> tuple[ProposedValue | None,
                                                                                         int | None]:
        if v is None or not v.strip():
            return None, None
        f = text.find(v, near=near)
        if f is None:
            reason = "not printed on the page" if near is None or text.find(v) is None else "not on the line's row"
            prop.dropped.append({"where": where, "field": field, "value": v[:200], "reason": reason})
            return None, None
        pv = f.provenance
        return ProposedValue(raw=" ".join(v.split()), page=pv.page, bbox=pv.bbox), f.row

    prop.header = {k: checked("header", k, answer["header"].get(k))[0] for k in hf}
    for n, ln in enumerate(answer["lines"], start=1):
        # one line = one printed row: the first value found anchors the row, the others must be on it (or the row
        # just above/below, for wrapped cells); a number borrowed from a note elsewhere on the page is dropped
        cells: dict[str, ProposedValue | None] = {}
        anchor: int | None = None
        for k in lf:
            cells[k], row = checked(f"line {n}", k, ln.get(k), anchor)
            if anchor is None and row is not None:
                anchor = row
        if any(cells.values()):
            prop.lines.append(cells)
    prop.reconciliation, prop.disagreements = reconcile(prop, profile, deterministic)
    return prop


def _number(raw: str | None, profile: Profile) -> Decimal | None:
    from po_core.assemble import Assembler

    return None if raw is None else parse_number(raw, Assembler(profile, None).numfmt).value


def reconcile(prop: Proposal, profile: Profile, deterministic: Order | None) -> tuple[list[Check], list[str]]:
    """Compare the proposal with what the document itself says. Every mismatch is a disagreement; so is having no
    signal at all to confirm the lines (then only the reviewer's own check stands between the proposal and approval)."""
    checks: list[Check] = []
    bad: list[str] = []
    qtys = []
    for n, ln in enumerate(prop.lines, start=1):
        q = ln.get(LineField.QUANTITY.value)
        v = _number(q.raw if q else None, profile)
        if v is None:
            bad.append(f"line {n} has no readable quantity")
        else:
            qtys.append(v)
    if prop.dropped:
        bad.append(f"{len(prop.dropped)} value(s) the model gave are not printed on the page (or not on the "
                   "line's row) and were dropped")
    if prop.truncated:
        bad.append(f"the page has more than {MAX_ROWS} rows; only the first {MAX_ROWS} were read")

    def signal(key: str) -> Decimal | None:
        if deterministic is not None:
            c = deterministic.header.get(key)
            if c is not None and isinstance(c.value, Decimal):
                return c.value
        pv = prop.header.get(key)
        return _number(pv.raw if pv else None, profile)

    here = [ln for ln in (deterministic.lines if deterministic else []) if page_of(ln.cells) == prop.page]
    others = [ln for ln in (deterministic.lines if deterministic else []) if page_of(ln.cells) != prop.page]
    other_qty = sum((c.value for ln in others if isinstance(c := ln.cells.get("quantity"), Cell)
                     and isinstance(c.value, Decimal)), Decimal(0))
    total = signal("printedTotalQuantity")
    if total is None:
        checks.append(Check(check="printedTotalQuantity", status="notEvaluated", detail="no printed total found"))
    else:
        s = sum(qtys, Decimal(0)) + other_qty
        ok = s == total and len(qtys) == len(prop.lines)
        extra = f" (with {len(others)} line(s) read from other pages)" if others else ""
        checks.append(Check(check="printedTotalQuantity", status="ok" if ok else "mismatch",
                            detail=f"lines sum to {s}{extra}, printed total {total}"))
        if not ok:
            bad.append(f"the proposed quantities sum to {s}, the printed total is {total}")
    count = signal("printedLineCount")
    if count is not None:
        n = len(prop.lines) + len(others)
        ok = Decimal(n) == count
        checks.append(Check(check="printedLineCount", status="ok" if ok else "mismatch",
                            detail=f"{n} lines, printed count {count}"))
        if not ok:
            bad.append(f"{n} lines in the order with this proposal, the document says {count}")
    if here:
        ok = len(here) == len(prop.lines)
        msg = f"{len(prop.lines)} lines proposed, the profile's rules read {len(here)} on page {prop.page}"
        checks.append(Check(check="parserRows", status="ok" if ok else "mismatch", detail=msg))
        if not ok:
            bad.append(msg)
    if not any(c.status in ("ok", "mismatch") for c in checks):
        bad.append("nothing printed on the document (total or line count) confirms the proposed lines")
    return checks, bad


def page_of(cells) -> int | None:
    """The page a line was read from (its first cell with a page)."""
    return next((c.provenance.page for c in cells.values() if c.provenance and c.provenance.page), None)


def apply(corrections: Corrections, raw: RawOrder, prop: Proposal, job_id: int, edit: EditInfo,
          *, header: bool = True, lines: bool = True) -> Corrections:
    """A reviewer applies a proposal: its header values become LLM-sourced header edits, and its lines replace the
    lines the profile's rules read on that page (deleted with the same edit info, so the change is reversible by
    the normal review actions). Disagreements found when reconciling travel with it and block approval."""
    llm_edit = edit.model_copy(update={"source": "llm", "llm_job_id": job_id})
    c = corrections.model_copy(deep=True)
    if header:
        for k, v in prop.header.items():
            if v is not None:
                c.header[k] = CellEdit(raw=v.raw, edit=llm_edit, provenance=_prov(v))
    if lines and prop.lines:
        keyed = [(f"r{i}", rl) for i, rl in enumerate(raw.lines, start=1)]
        keys = [k for k, rl in keyed if page_of(rl.cells) == prop.page and k not in c.deleted]
        before = [k for k, rl in keyed if (p := page_of(rl.cells)) is not None and p < prop.page]
        for k in keys:
            c.deleted[k] = edit
        after = before[-1] if before else None
        n = max((int(a.key[1:]) for a in c.added if a.key[1:].isdigit()), default=0)
        for ln in prop.lines:
            n += 1
            key = f"a{n}"
            c.added.append(AddedLine(key=key, after=after, edit=llm_edit))
            c.lines[key] = {f: CellEdit(raw=v.raw, edit=llm_edit, provenance=_prov(v))
                            for f, v in ln.items() if v is not None}
            after = key
    c.llm.append(LlmApplied(job_id=job_id, disagreements=list(prop.disagreements), edit=llm_edit))
    return c


def _prov(v: ProposedValue) -> Provenance:
    return Provenance(method=ExtractionMethod.LLM, page=v.page, bbox=v.bbox)
