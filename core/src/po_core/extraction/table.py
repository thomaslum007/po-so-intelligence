"""Line-table parser (§9, §10.1 steps 3-7).

Locate the header row by anchors -> derive column x-ranges (drawn borders when present, header
midpoints otherwise) -> cluster rows -> classify rows -> layout handling -> RawLines with provenance.

Implemented layouts: A (rowPerVariant) and D (variantRowsWithContinuedDescription).
B (sizeMatrix) and C (grouped) raise a blocking LAYOUT_NOT_IMPLEMENTED issue until built.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import pairwise

from po_core import issue_codes as ic
from po_core.documents.layout import TextRow
from po_core.documents.model import Page, Word
from po_core.extraction.header import PageRows
from po_core.extraction.text import alias_tokens, cell_text, find_label, key, provenance
from po_core.models import Cell, ProductGroup, RawCell, RawLine, Severity, ValidationIssue
from po_core.profiles.model import NUMERIC_LINE_FIELDS, Layout, LineField, LineTable
from po_core.profiles.safe_regex import bounded

CROSS_TOL = 1.5  # pt a word may overhang its column before it is flagged


class RowClass(StrEnum):
    HEADER = "header"
    DATA = "data"
    TOTAL = "total"
    CHARGE = "charge"
    COMMENT = "comment"
    CONTINUATION = "continuation"
    BLANK = "blank"
    UNKNOWN = "unknown"
    STOP = "stop"


@dataclass
class Column:
    label: str
    field: LineField
    hx0: float  # header words extent
    hx1: float
    x0: float = -math.inf
    x1: float = math.inf


@dataclass
class TableRow:
    index: int  # global table row index (provenance)
    page: int
    row: TextRow
    cells: dict[str, list[Word]] = field(default_factory=dict)  # field -> words
    cls: RowClass = RowClass.UNKNOWN

    def text(self, f: str) -> str:
        return cell_text(self.cells.get(f, []))

    def has(self, f: str) -> bool:
        return bool(self.cells.get(f))


@dataclass
class TableResult:
    lines: list[RawLine] = field(default_factory=list)
    groups: list[ProductGroup] = field(default_factory=list)
    total: TableRow | None = None
    comments: list[RawCell] = field(default_factory=list)
    issues: list[ValidationIssue] = field(default_factory=list)
    rows_by_page: dict[int, set[int]] = field(default_factory=dict)  # page -> row indices used by the table
    columns: list[Column] = field(default_factory=list)


def _issue(code: str, severity: Severity, blocking: bool, message: str, **kw) -> ValidationIssue:
    return ValidationIssue(code=code, severity=severity, blocking=blocking, message=message, **kw)


# ---------------------------------------------------------------------------
# Header row and columns
# ---------------------------------------------------------------------------


def find_header_row(rows: list[TextRow], anchors: list[str]) -> int | None:
    for i, r in enumerate(rows):
        if all(find_label(r.words, a) is not None for a in anchors):
            return i
    return None


def _valley(lo: float, hi: float, body: list[TextRow]) -> float | None:
    """Centre of the widest x-interval in [lo, hi] not covered by any body word (a whitespace valley).
    Separator rows ("-----") and prose rows that run across columns are ignored: they say nothing
    about where columns are."""
    rows = [r for r in body if _has_alnum(r.words) and not _is_prose(r.words)]
    spans = sorted((w.bbox.x0, w.bbox.x1) for r in rows for w in r.words if w.bbox.x1 > lo and w.bbox.x0 < hi)
    best: tuple[float, float] | None = None
    cur = lo
    for a, b in spans:
        if a > cur and (best is None or a - cur > best[1] - best[0]):
            best = (cur, a)
        cur = max(cur, b)
    if hi > cur and (best is None or hi - cur > best[1] - best[0]):
        best = (cur, hi)
    return None if best is None else (best[0] + best[1]) / 2


def locate_columns(header: TextRow | list[TextRow], cfg: LineTable, page: Page,
                   body: list[TextRow] | None = None) -> tuple[list[Column], list[str]]:
    """Match each configured column label to a word sequence in the header row(s). Longer labels
    first, so "ctn Q'TY" claims its words before "Q'TY" does. With a multi-row header band the
    anchor row (first in the list) is tried first, then the wrapped rows.

    Boundaries: a drawn vertical border in the gap between two headers if there is one; otherwise
    the widest whitespace valley in the body rows within that gap; otherwise the midpoint."""
    band = header if isinstance(header, list) else [header]
    used: list[set[int]] = [set() for _ in band]
    cols: list[Column] = []
    missing: list[str] = []
    for label, fld in sorted(cfg.columns.items(), key=lambda kv: -len(alias_tokens(kv[0]))):
        for row, row_used in zip(band, used, strict=True):
            hit = find_label(row.words, label, used=row_used)
            if hit is not None:
                row_used.update(range(hit.start, hit.end))
                ws = row.words[hit.start:hit.end]
                cols.append(Column(label=label, field=fld, hx0=ws[0].bbox.x0, hx1=ws[-1].bbox.x1))
                break
        else:
            missing.append(label)
    cols.sort(key=lambda c: c.hx0)

    # Vertical borders that cross the header row band (Excel cell borders).
    band_top, band_bottom = min(r.top for r in band), max(r.bottom for r in band)
    vx = sorted({round(r.x0, 1) for r in page.rules
                 if r.orientation == "v" and r.top <= band_bottom and r.bottom >= band_top})
    for a, b in pairwise(cols):
        in_gap = [x for x in vx if a.hx1 - 0.5 <= x <= b.hx0 + 0.5]
        mid = (a.hx1 + b.hx0) / 2
        border = min(in_gap, key=lambda x: abs(x - mid)) if in_gap else None
        if border is None:
            valley = _valley(a.hx1, b.hx0, body or [])
            border = valley if valley is not None else mid
        a.x1 = b.x0 = border
    if cols:
        left = [x for x in vx if x <= cols[0].hx0 + 0.5]
        right = [x for x in vx if x >= cols[-1].hx1 - 0.5]
        cols[0].x0 = max(left) if left else -math.inf
        cols[-1].x1 = min(right) if right else math.inf
    return cols, missing


def assign(row: TextRow, cols: list[Column]) -> tuple[dict[str, list[Word]], list[Word]]:
    """Each word goes to the column containing its centre. Returns cells and words that overhang."""
    cells: dict[str, list[Word]] = {}
    crossing: list[Word] = []
    for w in row.words:
        cx = (w.bbox.x0 + w.bbox.x1) / 2
        col = next((c for c in cols if c.x0 <= cx < c.x1), None)
        if col is None:  # outside the table's outer borders: nearest column
            col = min(cols, key=lambda c: min(abs(cx - c.x0), abs(cx - c.x1)))
        if w.bbox.x0 < col.x0 - CROSS_TOL or w.bbox.x1 > col.x1 + CROSS_TOL:
            crossing.append(w)
        cells.setdefault(str(col.field), []).append(w)
    return cells, crossing


# ---------------------------------------------------------------------------
# Row classification (§9.1)
# ---------------------------------------------------------------------------

_DESC = {LineField.DESCRIPTION, LineField.DESCRIPTION_FRAGMENT, LineField.NOTES}
_NUMERIC = {*NUMERIC_LINE_FIELDS, LineField.QUANTITY_WITH_UOM}


def classify(tr: TableRow, cfg: LineTable) -> RowClass:
    rr = cfg.row_rules
    if not _has_alnum(tr.row.words):
        return RowClass.BLANK  # empty, or a drawn-with-characters separator ("-----", "*****")
    first = key(tr.row.words[0].norm)
    if any(first.startswith(key(k)) for k in rr.stop_keywords):
        return RowClass.STOP
    word_keys = {key(w.norm) for w in tr.row.words}
    if any(key(k) in word_keys for k in rr.total_row_keywords):
        return RowClass.TOTAL
    if any(key(k) in word_keys for k in rr.charge_row_keywords):
        return RowClass.CHARGE
    filled = {f for f, ws in tr.cells.items() if ws}
    if rr.data_requires:
        # Explicit rule: only rows with one of these fields are lines; any other text row is a
        # description-only row (e.g. a description printed on the line below the quantity).
        desc_cls = RowClass.COMMENT if rr.description_only_rows == "comment" else RowClass.CONTINUATION
        if _is_prose(tr.row.words) and len(filled) >= 2:
            return desc_cls  # running text that spills across columns ("... white SS (300pcs)")
        if filled & set(rr.data_requires):
            return RowClass.DATA
        if filled & _NUMERIC:
            return RowClass.UNKNOWN  # has numbers but no required field: never merge it silently
        return desc_cls
    if LineField.PRODUCT_CODE in filled or LineField.QUANTITY in filled or LineField.QUANTITY_WITH_UOM in filled:
        return RowClass.DATA
    desc_only = filled and filled <= _DESC
    # Spreadsheet text overflow: one contiguous run of words that starts in a description column
    # but spills across a border ("Packing style:One Direction NEW Box Size").
    first_field = next((f for f, ws in tr.cells.items() if tr.row.words[0] in ws), None)
    overflow = first_field in _DESC and _contiguous(tr.row.words)
    if desc_only or overflow:
        return RowClass.COMMENT if rr.description_only_rows == "comment" else RowClass.CONTINUATION
    return RowClass.UNKNOWN


def _contiguous(words: list[Word], max_gap: float = 12.0) -> bool:
    return all(b.bbox.x0 - a.bbox.x1 <= max_gap for a, b in pairwise(words))


def _has_alnum(words: list[Word]) -> bool:
    return any(ch.isalnum() for w in words for ch in w.norm)


def _is_prose(words: list[Word]) -> bool:
    """One run of >= 3 closely spaced words: running text, not cells (cells have column gaps)."""
    return len(words) >= 3 and _contiguous(words)


# ---------------------------------------------------------------------------
# Parse
# ---------------------------------------------------------------------------


def parse_table(pages: list[Page], page_rows: list[PageRows], cfg: LineTable) -> TableResult:
    res = TableResult()
    if cfg.layout in (Layout.SIZE_MATRIX, Layout.GROUPED):
        res.issues.append(_issue(ic.LAYOUT_NOT_IMPLEMENTED, Severity.ERROR, True,
                                 f"layout '{cfg.layout}' is not implemented yet; no lines extracted"))
        return res

    cols: list[Column] = []
    table_rows: list[TableRow] = []
    state = "before"  # before -> data -> afterTotal -> done
    after_total: list[TableRow] = []
    idx = 0

    for page, pr in zip(pages, page_rows, strict=True):
        if state == "done":
            break
        hdr = find_header_row(pr.rows, cfg.header_anchors)
        if hdr is not None:
            lo = max(0, hdr - cfg.header_rows_above)
            hi = min(len(pr.rows), hdr + 1 + cfg.header_rows_below)
            band = [pr.rows[hdr], *pr.rows[lo:hdr], *pr.rows[hdr + 1:hi]]  # anchor row first
            body = pr.rows[hi:]
            stop_at = next((i for i, r in enumerate(body) if r.words and any(
                key(r.words[0].norm).startswith(key(k)) for k in cfg.row_rules.stop_keywords)), len(body))
            new_cols, missing = locate_columns(band, cfg, page, body[:stop_at])
            if not cols:  # first header: report missing columns once
                for m in missing:
                    res.issues.append(_issue(ic.COLUMN_NOT_FOUND, Severity.WARNING, False,
                                             f"column '{m}' not found in the table header", field=m))
            cols = new_cols
            res.rows_by_page.setdefault(page.number, set()).update(range(lo, hi))
            start = hi
            if state == "before":
                state = "data"
        elif state in ("data", "afterTotal") and cols:
            start = 0  # continuation page without a repeated header
        else:
            continue

        for ri in range(start, len(pr.rows)):
            tr = TableRow(index=idx, page=page.number, row=pr.rows[ri])
            idx += 1
            tr.cells, crossing = assign(tr.row, cols)
            tr.cls = classify(tr, cfg)
            if tr.cls == RowClass.STOP:
                state = "done"
                break
            res.rows_by_page.setdefault(page.number, set()).add(ri)
            if state == "afterTotal":
                if tr.cls != RowClass.BLANK:
                    after_total.append(tr)
                continue
            if tr.cls == RowClass.TOTAL:
                res.total = tr
                if cfg.row_rules.stop_after_total:
                    state = "afterTotal"
                continue
            if tr.cls == RowClass.DATA and crossing:
                res.issues.append(_issue(
                    ic.WORD_CROSSES_COLUMN, Severity.WARNING, False,
                    f"row {tr.index}: {', '.join(repr(w.text) for w in crossing)} overhang(s) a column border",
                    evidence={"page": tr.page, "words": [w.text for w in crossing]}))
            table_rows.append(tr)

    if not cols:
        res.issues.append(_issue(ic.TABLE_NOT_FOUND, Severity.ERROR, True,
                                 f"line table header not found (anchors {cfg.header_anchors})",
                                 recommended_action="Check the header anchors in the profile, or teach the table"))
        return res
    res.columns = cols

    if res.total is None and cfg.row_rules.total_row_keywords:
        res.issues.append(_issue(ic.TOTAL_ROW_NOT_FOUND, Severity.WARNING, False,
                                 "no total row found; printed totals cannot be reconciled"))
    if after_total:
        blocking = cfg.row_rules.after_total_rows == "block"
        res.issues.append(_issue(
            ic.ROWS_AFTER_TOTAL, Severity.ERROR if blocking else Severity.WARNING, blocking,
            f"{len(after_total)} row(s) appear after the total row and were NOT extracted as lines",
            evidence={"page": after_total[0].page, "rows": [r.row.text for r in after_total]},
            recommended_action="Decide whether these are order lines (e.g. packaging materials); update the profile"))

    _build_lines(table_rows, cfg, res)
    return res


def _cell(words: list[Word], tr: TableRow, label: str) -> RawCell:
    return RawCell(raw=cell_text(words), provenance=provenance(words, table_row=tr.index, column=label))


def _derive(lines: list[RawLine], cfg: LineTable) -> None:
    """Profile derive rules, in order. The derived cell keeps the source cell's provenance (the
    value came from that text) and names the rule in its column. A target that already has a value
    from its own column is left alone; a non-match leaves the target empty, so the usual
    missing-field checks report it."""
    rules = [(d, re.compile(d.regex)) for d in cfg.derive]
    for ln in lines:
        for d, rx in rules:
            src = ln.cells.get(str(d.source))
            if src is None or not src.raw:
                continue
            if d.target != d.source and str(d.target) in ln.cells:
                continue
            m = rx.search(bounded(src.raw))
            if m is None or not m.group("value"):
                continue
            prov = src.provenance.model_copy(update={"column": f"{d.source}->{d.target}"}) if src.provenance else None
            ln.cells[str(d.target)] = RawCell(raw=m.group("value"), provenance=prov)


def _build_lines(rows: list[TableRow], cfg: LineTable, res: TableResult) -> None:
    label_of = {str(f): lbl for lbl, f in cfg.columns.items()}
    layout_d = cfg.layout == Layout.VARIANT_ROWS_WITH_CONTINUED_DESCRIPTION
    size_rx = [re.compile(p) for p in cfg.size_attribute_patterns]
    group: ProductGroup | None = None
    group_code: str | None = None

    for tr in rows:
        if tr.cls == RowClass.BLANK:
            continue
        if tr.cls in (RowClass.COMMENT, RowClass.CONTINUATION, RowClass.UNKNOWN, RowClass.CHARGE):
            words = tr.row.words
            if tr.cls == RowClass.CONTINUATION and res.lines:
                # wrapped text: append to the previous line's description
                prev = res.lines[-1]
                f = str(LineField.DESCRIPTION)
                old = prev.cells.get(f)
                prev.cells[f] = RawCell(raw=((old.raw + " ") if old and old.raw else "") + tr.row.text,
                                        provenance=old.provenance if old else
                                        provenance(words, table_row=tr.index, column="description (continuation row)"))
                continue
            res.comments.append(RawCell(raw=tr.row.text, provenance=provenance(words, table_row=tr.index)))
            code, sev = {
                RowClass.COMMENT: (ic.TABLE_COMMENT_ROW, Severity.INFO),
                RowClass.CHARGE: (ic.TABLE_COMMENT_ROW, Severity.WARNING),
                RowClass.UNKNOWN: (ic.UNKNOWN_ROW, Severity.WARNING),
            }[tr.cls]
            res.issues.append(_issue(code, sev, False, f"{tr.cls} row kept as text, not a line: '{tr.row.text}'",
                                     evidence={"page": tr.page, "tableRow": tr.index}))
            continue

        # DATA row
        line_no = len(res.lines) + 1
        cells: dict[str, RawCell] = {}
        for f, ws in tr.cells.items():
            if not ws or f == LineField.IGNORE:
                continue
            if layout_d and f == LineField.DESCRIPTION_FRAGMENT:
                continue
            cells[f] = _cell(ws, tr, label_of.get(f, f))

        if layout_d:
            code_key = key(tr.text(LineField.PRODUCT_CODE)) or group_code
            if group is None or code_key != group_code:
                group = ProductGroup(id=f"G{len(res.groups) + 1}", product_code=tr.text(LineField.PRODUCT_CODE) or None,
                                     description="")
                res.groups.append(group)
                group_code = code_key
            frag_words = tr.cells.get(str(LineField.DESCRIPTION_FRAGMENT), [])
            if frag_words:
                frag = _cell(frag_words, tr, label_of.get(str(LineField.DESCRIPTION_FRAGMENT), "description"))
                group.fragments.append(Cell(raw=frag.raw, value=frag.raw, provenance=frag.provenance))
                group.description = (group.description + " " + (frag.raw or "")).strip()
                for rx in size_rx:
                    for m in rx.finditer(bounded(frag.raw or "")):
                        if cfg.size_attribute_meaning is None:
                            res.issues.append(_issue(
                                ic.SIZE_ATTRIBUTE_UNCONFIRMED, Severity.WARNING, False,
                                f"line {line_no}: '{m.group(0)}' may be a per-size attribute; meaning not confirmed",
                                line_no=line_no, field="descriptionFragment",
                                evidence={"fragment": frag.raw, "match": m.group(0)},
                                recommended_action="Set lineTable.sizeAttributeMeaning in the profile (§27 #7)"))
                        elif cfg.size_attribute_meaning == "perSizeAttribute":
                            cells[str(LineField.NOTES)] = RawCell(raw=m.group(0), provenance=frag.provenance)
            if LineField.PRODUCT_CODE not in cells and group.product_code:
                cells[str(LineField.PRODUCT_CODE)] = RawCell(raw=group.product_code, provenance=None)

        res.lines.append(RawLine(source_row=tr.index, product_group_id=group.id if layout_d and group else None,
                                 cells=cells))
    _derive(res.lines, cfg)
