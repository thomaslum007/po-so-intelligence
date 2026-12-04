"""ParsedDocument + Profile -> RawOrder (§10.1). Deterministic; no LLM."""

from __future__ import annotations

from po_core import issue_codes as ic
from po_core.documents.layout import cluster_rows
from po_core.documents.model import ParsedDocument
from po_core.extraction.header import PageRows, extract_field
from po_core.extraction.table import parse_table
from po_core.extraction.text import cell_text, provenance
from po_core.models import DeliveryType, RawCell, RawOrder, Severity, ValidationIssue
from po_core.profiles.model import HeaderStrategy, LineField, Profile


def extract(doc: ParsedDocument, profile: Profile) -> RawOrder:
    issues: list[ValidationIssue] = []
    for p in doc.pages:
        if p.needs_ocr:
            issues.append(ValidationIssue(
                code=ic.PAGE_NEEDS_OCR, severity=Severity.ERROR, blocking=True,
                message=f"page {p.number}: text layer is {p.text_layer} ({'; '.join(p.text_layer_reasons)}); "
                        "OCR is not available yet, so this page was not read",
                evidence={"page": p.number}))

    usable = [p for p in doc.pages if not p.needs_ocr]
    page_rows = [PageRows(p.number, cluster_rows(p.words)) for p in usable]

    table = parse_table(usable, page_rows, profile.line_table)
    issues.extend(table.issues)

    header: dict[str, RawCell] = {}
    delivery_type: DeliveryType | None = None
    for fkey, rule in [*profile.header.items(), *profile.extra_fields.items()]:
        if rule.strategy == HeaderStrategy.TOTAL_ROW:
            if table.total is not None and rule.total_column is not None:
                ws = table.total.cells.get(str(rule.total_column), [])
                if rule.total_column == LineField.QUANTITY_WITH_UOM:
                    # "22,600 boxes": the printed total is the number; the unit is checked per line.
                    ws = [w for w in ws if any(ch.isdigit() for ch in w.norm)]
                if ws:
                    header[str(fkey)] = RawCell(raw=cell_text(ws),
                                                provenance=provenance(ws, table_row=table.total.index,
                                                                      column="total"))
            continue
        hv = extract_field(rule, page_rows, table.rows_by_page)
        if hv is None:
            continue
        header[str(fkey)] = hv.cell
        if fkey == "delivery" and hv.prefix_type:
            delivery_type = DeliveryType(hv.prefix_type)

    return RawOrder(document_hash=doc.sha256, source_name=doc.source_name, header=header,
                    delivery_type=delivery_type, product_groups=table.groups, lines=table.lines,
                    comments=table.comments, extraction_issues=issues)
