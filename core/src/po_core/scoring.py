"""Ground truth and accuracy scoring (§2.2, §23.1, §23.3).

Ground truth lives next to each document as ``<name>.truth.json``. Values are the *correct business
values* in normalized form. ``null`` means "not yet decided": the field is not scored (it is listed so
the gap stays visible), never guessed.

Metrics per document and per customer:
- header field accuracy, line field accuracy, line-level accuracy (every scored field right)
- missed lines (in truth, not extracted) and extra lines (extracted, not in truth)
- **silent errors**: wrong values with no issue raised on that line/field. These would pass a reviewer
  who trusts the flags, so they proxy the critical escape rate. A missed line counts as flagged only when a
  blocking document-level issue stops the order, or when an unmatched extracted line in the same slot
  (between the neighbouring matched lines) has a blocking issue: that is the misread version of the line
  (e.g. an OCR-misread product code), and the reviewer must resolve it before approval.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from po_core.models import Order, OrderLine

TRUTH_SUFFIX = ".truth.json"
LINE_KEY_FIELDS = ("productCode", "colour", "size")


class GroundTruth(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    document: str
    customer: str
    status: Literal["draft", "verified"]  # only "verified" truth supports accuracy claims
    labelled_by: str
    verified_by: str | None = None
    notes: str | None = None
    header: dict[str, str | None] = Field(default_factory=dict)
    lines: list[dict[str, str | None]] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)  # content whose treatment is not yet decided


def load_truth(path: str | Path) -> GroundTruth:
    return GroundTruth.model_validate_json(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


def same(sys_value: Any, truth: str) -> bool:
    if sys_value is None:
        return False
    if isinstance(sys_value, date):
        return sys_value.isoformat() == truth
    if isinstance(sys_value, Decimal):
        try:
            return sys_value == Decimal(truth)
        except InvalidOperation:
            return False
    return str(sys_value).strip() == truth.strip()


def header_value(order: Order, key: str) -> Any:
    if key == "deliveryType":
        return order.header.delivery_type
    if key == "deliveryTerm":
        return order.header.delivery_term
    c = order.header.get(key)
    return None if c is None else c.value


def line_value(ln: OrderLine, key: str) -> Any:
    if key == "quantity":
        return ln.ordered_quantity
    if key == "uom":
        return ln.ordered_uom
    if key == "skuKey":
        return ln.sku_key
    if key == "baseQuantity":
        return ln.base_quantity
    return ln.value(key)


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass
class FieldResult:
    scope: str  # "header" or "line N"
    field: str
    truth: str | None
    got: Any
    correct: bool | None  # None = not scored (truth undecided)
    flagged: bool  # an issue exists on this field/line

    @property
    def silent_error(self) -> bool:
        return self.correct is False and not self.flagged


@dataclass
class DocScore:
    document: str
    truth_status: str
    fields: list[FieldResult] = field(default_factory=list)
    truth_lines: int = 0
    extracted_lines: int = 0
    missed_lines: list[int] = field(default_factory=list)  # truth line numbers
    extra_lines: list[int] = field(default_factory=list)  # system line numbers
    lines_all_correct: int = 0
    unresolved: list[str] = field(default_factory=list)
    blocking_issues: int = 0

    def _acc(self, header: bool) -> tuple[int, int]:
        fs = [f for f in self.fields if f.correct is not None and (f.scope == "header") == header]
        return sum(f.correct for f in fs), len(fs)

    @property
    def header_acc(self) -> tuple[int, int]:
        return self._acc(True)

    @property
    def line_field_acc(self) -> tuple[int, int]:
        return self._acc(False)

    @property
    def silent_errors(self) -> list[FieldResult]:
        return [f for f in self.fields if f.silent_error]


def _align(truth: list[dict[str, str | None]], lines: list[OrderLine]) -> list[tuple[int, int | None]]:
    """Greedy in-order alignment on the non-null key fields (productCode, colour, size)."""
    out: list[tuple[int, int | None]] = []
    nxt = 0
    for ti, t in enumerate(truth):
        keys = {k: v for k, v in t.items() if k in LINE_KEY_FIELDS and v is not None}
        hit = None
        for si in range(nxt, len(lines)):
            if all(same(line_value(lines[si], k), v) for k, v in keys.items()):
                hit = si
                break
        out.append((ti, hit))
        if hit is not None:
            nxt = hit + 1
    return out


def score(order: Order, truth: GroundTruth) -> DocScore:
    ds = DocScore(document=truth.document, truth_status=truth.status, truth_lines=len(truth.lines),
                  extracted_lines=len(order.lines), unresolved=list(truth.unresolved),
                  blocking_issues=sum(i.blocking for i in order.issues))
    flagged_header = {i.field for i in order.issues if i.line_no is None and i.field}
    flagged_lines = {i.line_no for i in order.issues if i.line_no is not None}
    # A missed line is visible to the reviewer only if a blocking document-level issue (e.g. TABLE_NOT_FOUND,
    # a column-total mismatch) stops the order. Otherwise a missing line is a silent error.
    doc_blocked = any(i.blocking and i.line_no is None for i in order.issues)

    for k, tv in truth.header.items():
        got = header_value(order, k)
        flagged = k in flagged_header or (k in ("deliveryType", "deliveryTerm") and "delivery" in flagged_header)
        ds.fields.append(FieldResult("header", k, tv, got, None if tv is None else same(got, tv), flagged))

    blocked_lines = {i.line_no for i in order.issues if i.blocking and i.line_no is not None}
    alignment = _align(truth.lines, order.lines)
    matched_sys: set[int] = set()
    for ti, si in alignment:
        t = truth.lines[ti]
        if si is None:
            ds.missed_lines.append(ti + 1)
            lo = max((h + 1 for _, h in alignment[:ti] if h is not None), default=0)
            hi = min((h for _, h in alignment[ti + 1:] if h is not None), default=len(order.lines))
            in_slot = any(order.lines[j].line_no in blocked_lines for j in range(lo, hi))
            for k, tv in t.items():
                ds.fields.append(FieldResult(f"line {ti + 1}", k, tv, None, None if tv is None else False,
                                             doc_blocked or in_slot))
            continue
        matched_sys.add(si)
        ln = order.lines[si]
        all_ok = True
        for k, tv in t.items():
            got = line_value(ln, k)
            ok = None if tv is None else same(got, tv)
            all_ok &= ok is not False
            ds.fields.append(FieldResult(f"line {ti + 1}", k, tv, got, ok, ln.line_no in flagged_lines))
        ds.lines_all_correct += all_ok
    ds.extra_lines = [order.lines[i].line_no for i in range(len(order.lines)) if i not in matched_sys]
    return ds


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _pct(a: int, b: int) -> str:
    return "n/a" if b == 0 else f"{a}/{b} ({100 * a / b:.1f}%)"


def report_markdown(scores: Iterable[DocScore], title: str) -> str:
    scores = list(scores)
    out = [f"# {title}", ""]
    if any(s.truth_status != "verified" for s in scores):
        out += ["> **Draft ground truth.** Some truth files are not human-verified; these numbers are not "
                "accuracy claims (§23.1).", ""]
    hc = sum(s.header_acc[0] for s in scores), sum(s.header_acc[1] for s in scores)
    lc = sum(s.line_field_acc[0] for s in scores), sum(s.line_field_acc[1] for s in scores)
    tl = sum(s.truth_lines for s in scores)
    la = sum(s.lines_all_correct for s in scores)
    silent = sum(len(s.silent_errors) for s in scores)
    out += [
        "| Metric | Result |", "|---|---|",
        f"| Documents | {len(scores)} |",
        f"| Header fields correct | {_pct(*hc)} |",
        f"| Line fields correct | {_pct(*lc)} |",
        f"| Lines fully correct (line-level accuracy, §2.2) | {_pct(la, tl)} |",
        f"| Missed lines / extra lines | {sum(len(s.missed_lines) for s in scores)} / "
        f"{sum(len(s.extra_lines) for s in scores)} |",
        f"| **Silent errors** (wrong, no issue raised) | **{silent}** |",
        "",
    ]
    for s in scores:
        out += [f"## {s.document}  (truth: {s.truth_status})", "",
                f"- Header {_pct(*s.header_acc)} · line fields {_pct(*s.line_field_acc)} · "
                f"lines fully correct {_pct(s.lines_all_correct, s.truth_lines)} · "
                f"extracted {s.extracted_lines} lines · blocking issues {s.blocking_issues}"]
        if s.missed_lines:
            out.append(f"- Missed truth lines: {s.missed_lines}")
        if s.extra_lines:
            out.append(f"- Extra system lines: {s.extra_lines}")
        wrong = [f for f in s.fields if f.correct is False]
        if wrong:
            out += ["", "| Where | Field | Expected | Got | Flagged |", "|---|---|---|---|---|"]
            out += [f"| {f.scope} | {f.field} | {f.truth!r} | {f.got!s} | {'yes' if f.flagged else '**NO**'} |"
                    for f in wrong]
        unscored = [f"{f.scope}.{f.field}" for f in s.fields if f.correct is None]
        if unscored:
            out.append(f"- Not scored (truth undecided): {', '.join(unscored)}")
        if s.unresolved:
            out.append("- Unresolved content: " + "; ".join(s.unresolved))
        out.append("")
    return "\n".join(out)
