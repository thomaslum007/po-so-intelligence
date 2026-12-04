"""Profile bootstrapping (§8.4): 2–5 sample POs of a new customer -> a *draft* profile for an administrator.

The model only proposes structure: which row is the table heading, what each column means, which labels the header
fields have and what the total row says. Everything it proposes is checked against the samples' own words, and every
value-level setting is decided by deterministic code from the samples:
- date formats: the candidate formats that read the printed date of *every* sample are kept; if two of them read a
  sample differently, all stay and the date parser raises DATE_AMBIGUOUS (§25 rule 8: never guess);
- number separators: only set when a sample shows them unambiguously (e.g. "1,200.50"); otherwise left unset, so
  the parser flags the number;
- size/colour dictionaries: the values printed in the samples as *unconfirmed* identity entries.
Every assumption is written into the profile's notes. The result is a draft: it must be tested, regression-run and
approved like any other version.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from po_core.documents.model import ParsedDocument
from po_core.extraction import extract
from po_core.extraction.text import find_label
from po_core.llm.client import GUARD, LLMClient, untrusted_block
from po_core.llm.evidence import DocumentText
from po_core.normalize.dates import parse_date
from po_core.profiles.loader import profile_problems, validate_profile_data
from po_core.profiles.model import HeaderField, Layout, LineField

MIN_SAMPLES, MAX_SAMPLES = 2, 5
MAX_ROWS = 120
VOCAB = ("item", "code", "article", "style", "product", "description", "colour", "color", "size", "qty", "quantity",
         "q'ty", "unit", "uom", "price", "amount", "total", "pcs", "ctn", "carton", "box")
DATE_FORMATS = ("YYYY-MM-DD", "YYYY/MM/DD", "YYYY.MM.DD", "DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY",
                "DD.MM.YYYY", "D Mon YYYY", "DD-Mon-YYYY", "DD-Mon-YY", "Mon D, YYYY", "Month D, YYYY",
                "D Month YYYY", "DD/MM/YY", "MM/DD/YY")
# A short vocabulary a small model can use reliably; anything else is configured by hand.
COLUMN_FIELDS = {
    "productCode": "item / article / style / product code", "description": "item description or name",
    "colour": "colour", "size": "size", "quantity": "ordered quantity", "uom": "unit of measure (PCS, CTN, ...)",
    "unitPrice": "price per unit", "amount": "line amount (quantity x price)", "lineDeliveryDate": "delivery date",
    "barcode": "barcode / EAN / JAN", "ignore": "anything else"}
BOOTSTRAP_LINE_FIELDS = list(COLUMN_FIELDS)
HEADER_FIELDS = [f.value for f in HeaderField if f not in (HeaderField.PRINTED_TOTAL_QUANTITY,
                                                           HeaderField.PRINTED_TOTAL_PACKAGES,
                                                           HeaderField.PRINTED_TOTAL_AMOUNT)]
HEADER_TYPES = {"poDate": "date", "delivery": "dateOrTerm", "printedLineCount": "integer",
                "specialInstructions": "text"}

SYSTEM = GUARD + (
    " Task: describe the layout of a customer's purchase order so a rule-based parser can read it. 'headerRow': the "
    "number N of the row 'rN' that holds the line-table column headings. 'columns': every heading in that row, "
    "exactly as printed, with the field it holds: " + "; ".join(f"{k} = {v}" for k, v in COLUMN_FIELDS.items()) +
    ". 'layout': rowPerVariant if each table row is one ordered item; sizeMatrix only if sizes are printed as column "
    "headings; grouped if a product row is followed by its variant rows. 'sizeColumns': for sizeMatrix only, each "
    "size heading; otherwise empty. 'totalRowLabel': the first word of the total row, or null. 'header': for each "
    "order header field printed above the table, its label exactly as printed (poNumber = purchase order number, "
    "poDate = order date). 'defaultUom': a unit of measure printed once for all lines, else null."
)


def schema() -> dict[str, Any]:
    s = {"type": "string", "minLength": 1, "maxLength": 60}
    return {"type": "object", "additionalProperties": False,
            "required": ["headerRow", "columns", "layout", "sizeColumns", "totalRowLabel", "header", "defaultUom"],
            "properties": {
                "headerRow": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS},
                "columns": {"type": "array", "maxItems": 30, "items": {
                    "type": "object", "additionalProperties": False, "required": ["heading", "field"],
                    "properties": {"heading": s, "field": {"enum": BOOTSTRAP_LINE_FIELDS}}}},
                "layout": {"enum": [Layout.ROW_PER_VARIANT.value, Layout.SIZE_MATRIX.value, Layout.GROUPED.value]},
                "sizeColumns": {"type": "array", "maxItems": 30, "items": s},
                "totalRowLabel": {"type": ["string", "null"], "maxLength": 60},
                "header": {"type": "array", "maxItems": len(HEADER_FIELDS), "items": {
                    "type": "object", "additionalProperties": False, "required": ["field", "label"],
                    "properties": {"field": {"enum": HEADER_FIELDS}, "label": s}}},
                "defaultUom": {"type": ["string", "null"], "maxLength": 20}}}


class SampleResult(BaseModel):
    index: int
    lines: int
    blocking: list[str] = Field(default_factory=list)  # issue codes that would block approval (test mode)
    warnings: list[str] = Field(default_factory=list)


class Bootstrap(BaseModel):
    profile: dict[str, Any]
    assumptions: list[str]
    rejected: list[str]  # proposals that failed the check against the samples
    problems: list[dict[str, str]]  # schema problems (should be empty)
    samples: list[SampleResult] = Field(default_factory=list)
    model: str


def candidate_rows(text: DocumentText) -> list[int]:
    """Rows (1-based) with at least two table-heading words: a hint for the model and a check on its answer."""
    out = []
    for i, (_, r) in enumerate(text.rows[:MAX_ROWS], start=1):
        words = {w.text.casefold().strip(".:#") for w in r.words}
        if sum(1 for v in VOCAB if v in words) >= 2:
            out.append(i)
    return out


def infer_date_formats(raws: list[str]) -> tuple[list[str], list[str]]:
    """Formats that read every sample's date; notes about what was found."""
    if not raws:
        return [], ["no printed PO date found in the samples: date formats must be set by hand"]
    keep = [f for f in DATE_FORMATS if all(parse_date(r, [f], None).value is not None for r in raws)]
    if not keep:
        return [], [f"no known date format reads all sample dates ({len(raws)} found): set date formats by hand"]
    notes = [f"date formats {', '.join(keep)} read all {len(raws)} sample date(s)"]
    if any(parse_date(r, keep, None).value is None for r in raws):
        notes.append("the samples do not decide between these formats (day/month could be swapped): the parser "
                     "will flag such dates as ambiguous until an administrator removes the wrong format")
    return keep, notes


_COMMA_THOUSANDS = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$|^\d+\.\d{1,2}$")
_DOT_THOUSANDS = re.compile(r"^\d{1,3}(\.\d{3})+(,\d+)?$|^\d+,\d{1,2}$")


def infer_separators(raws: list[str]) -> tuple[dict[str, str], list[str]]:
    a = [r for r in raws if _COMMA_THOUSANDS.match(r.strip())]
    b = [r for r in raws if _DOT_THOUSANDS.match(r.strip())]
    if a and not b:
        return {"thousandsSeparator": ",", "decimalSeparator": "."}, [
            f"numbers use ',' for thousands and '.' for decimals (seen e.g. {a[0]!r})"]
    if b and not a:
        return {"thousandsSeparator": ".", "decimalSeparator": ","}, [
            f"numbers use '.' for thousands and ',' for decimals (seen e.g. {b[0]!r})"]
    if a and b:
        return {}, ["the samples use both number conventions: separators left unset (numbers will be flagged)"]
    return {}, ["the samples show no thousands or decimal separator: separators left unset"]


def bootstrap(client: LLMClient, samples: list[ParsedDocument], customer_code: str, customer_name: str,
              profile_version: int = 1) -> Bootstrap:
    if not MIN_SAMPLES <= len(samples) <= MAX_SAMPLES:
        raise ValueError(f"bootstrapping needs {MIN_SAMPLES}–{MAX_SAMPLES} samples, got {len(samples)}")
    texts = [DocumentText(d) for d in samples]
    if any(not t.rows for t in texts):
        raise ValueError("a sample has no text layer (scanned samples need OCR first)")
    first = texts[0]
    hints = candidate_rows(first)
    block, _ = untrusted_block(first.numbered(MAX_ROWS))
    user = (f"Rows that look like table headings: {', '.join(f'r{i}' for i in hints) or 'none found'}.\n"
            f"Sample 1 of {len(samples)}, one printed row per line:\n{block}")
    a = client.chat_json(SYSTEM, user, schema())
    assumptions: list[str] = []
    rejected: list[str] = []

    # --- table heading row and columns: every heading must be printed in that row --------------------------------
    hr = first.row(a["headerRow"])
    if hr is None:
        raise ValueError(f"the model named heading row r{a['headerRow']}, which does not exist")
    words = hr[1].words
    columns: dict[str, str] = {}
    for c in a["columns"]:
        if c["field"] == LineField.IGNORE.value and c["heading"] not in columns:
            columns[c["heading"]] = c["field"]
        elif find_label(words, c["heading"]) is None:
            rejected.append(f"column {c['heading']!r} is not in heading row r{a['headerRow']}")
        else:
            columns[c["heading"]] = c["field"]
    size_columns = {}
    layout = a["layout"]
    if layout == Layout.SIZE_MATRIX.value:
        for s in a["sizeColumns"]:
            if find_label(words, s) is None:
                rejected.append(f"size column {s!r} is not in heading row r{a['headerRow']}")
            else:
                size_columns[s] = s
        if not size_columns:
            rejected.append("layout sizeMatrix without size columns: using rowPerVariant")
            layout = Layout.ROW_PER_VARIANT.value
    mapped = set(columns.values())
    if LineField.QUANTITY.value not in mapped and not size_columns:
        raise ValueError("no quantity column could be confirmed in the heading row; the samples need a profile "
                         "written by hand")
    anchors = [h for h, f in columns.items() if f != LineField.IGNORE.value][:3]
    missing = [i for i, t in enumerate(texts[1:], start=2)
               if not any(all(find_label(r.words, h) is not None for h in anchors) for _, r in t.rows)]
    if missing:
        assumptions.append(f"the heading row was not found in sample(s) {missing}: their layout may differ")

    # --- header labels: must be printed in every sample ------------------------------------------------------------
    header: dict[str, Any] = {}
    for h in a["header"]:
        if h["field"] in header:
            continue
        label = label_only(h["label"])
        if label != h["label"]:
            assumptions.append(f"{h['field']} label {h['label']!r} trimmed to {label!r} (trailing words with digits "
                               "are values, not label text)")
        absent = [i for i, t in enumerate(texts, start=1) if not t.contains_text(label)]
        if absent:
            rejected.append(f"{h['field']} label {label!r} is not printed in sample(s) {absent}")
            continue
        where = label_position(texts, label)
        header[h["field"]] = {"aliases": [label], "type": HEADER_TYPES.get(h["field"], "string"),
                              "strategy": "labelRight" if where == "right" else "labelBelow",
                              "required": h["field"] in ("poNumber", "poDate")}
    for f in ("poNumber", "poDate"):
        if f not in header:
            assumptions.append(f"no label for {f} was confirmed: add it by hand or teach it in the review screen")

    total = a["totalRowLabel"]
    if total and not all(t.contains_text(total) for t in texts):
        rejected.append(f"total row label {total!r} is not printed in every sample")
        total = None
    row_rules: dict[str, Any] = {"totalRowKeywords": [total]} if total else {}
    qty_col = LineField.QUANTITY.value in mapped
    if total and qty_col:
        header["printedTotalQuantity"] = {"strategy": "totalRow", "totalColumn": "quantity", "type": "decimal"}

    uom = a["defaultUom"]
    if LineField.UOM.value in mapped:
        uom_source, default_uom = ["column"], None
    elif uom and all(t.find(uom) is not None for t in texts):
        uom_source, default_uom = ["customerDefault"], uom
        assumptions.append(f"no unit column: every line is taken as {uom!r} (printed on every sample)")
    else:
        uom_source, default_uom = ["column"], None  # no unit read: every line is flagged until one is set
        assumptions.append("no unit column and no unit printed on every sample: lines will have no unit until a "
                           "default unit (§27) is set by hand")

    line_table: dict[str, Any] = {"layout": layout, "headerAnchors": anchors or list(size_columns)[:2],
                                  "columns": columns, "rowRules": row_rules}
    if size_columns:
        line_table["sizeColumns"] = size_columns
    required = [f for f in ("productCode", "colour", "size", "quantity") if f in mapped or
                (f == "size" and size_columns)] + ["uom"]
    checks: list[dict[str, Any]] = []
    if "printedTotalQuantity" in header:
        checks.append({"type": "columnTotal", "field": "quantity", "printedTotal": "printedTotalQuantity",
                       "blocking": True})
    checks.append({"type": "skuMaster", "blocking": True})
    data: dict[str, Any] = {
        "schemaVersion": 1, "customerCode": customer_code, "customerName": customer_name,
        "profileVersion": profile_version, "status": "draft", "header": header, "lineTable": line_table,
        "uomSource": uom_source, "validation": {"requiredLineFields": required, "checks": checks}}
    if default_uom:
        data["defaultUom"] = default_uom

    # --- layout: the model's choice and the plain one, judged by the samples' own printed totals -------------------
    candidates = [layout] + ([Layout.ROW_PER_VARIANT.value] if layout != Layout.ROW_PER_VARIANT.value else [])
    scored = []
    for lay in candidates:
        d = {**data, "lineTable": {**line_table, "layout": lay}}
        d, notes = _value_settings(d, samples)
        scored.append((_totals_agree(d, samples), -len(scored), lay, d, notes))
    agree, _, chosen, data, notes = max(scored)
    assumptions += notes
    if chosen != layout:
        rejected.append(f"layout {layout}: the samples' lines add up to their printed totals in fewer samples than "
                        f"with {chosen}")
    assumptions.append(f"layout {chosen}: lines add up to the printed total in {agree} of {len(samples)} sample(s)"
                       if "printedTotalQuantity" in header else
                       f"layout {chosen}: no printed total to confirm the lines; check the sample results")
    assumptions.append(f"drafted by LLM {client.model} from {len(samples)} samples; checked against the samples' "
                       "text; not approved")
    data["notes"] = ("Bootstrap assumptions: " + " | ".join(assumptions))[:2000]

    problems = profile_problems(data)
    result = Bootstrap(profile=data, assumptions=assumptions, rejected=rejected, problems=problems, model=client.model)
    if not problems:
        result.samples = _try_samples(samples, data)
    return result


def label_only(label: str) -> str:
    """Drop trailing words that contain a digit: small models often copy the value with its label
    ("DATE 2026-12-01"). A label made only of such words is kept as it is (and then usually rejected)."""
    words = label.split()
    while len(words) > 1 and any(ch.isdigit() for ch in words[-1]):
        words.pop()
    return " ".join(words)


def label_position(texts: list[DocumentText], label: str) -> str:
    """'right' if the label is followed by words on its own row in most samples, else 'below'."""
    votes = []
    for t in texts:
        for _, r in t.rows:
            hit = find_label(r.words, label)
            if hit is not None:
                votes.append(hit.end < len(r.words) or bool(hit.remainder))
                break
    return "right" if not votes or sum(votes) * 2 >= len(votes) else "below"


def _value_settings(data: dict[str, Any], samples: list[ParsedDocument]) -> tuple[dict[str, Any], list[str]]:
    """Date formats, separators and candidate dictionaries from a deterministic pass over the samples."""
    notes: list[str] = []
    draft = validate_profile_data(data)
    raws = [extract(d, draft) for d in samples]
    dates = [r.header["poDate"].raw for r in raws if "poDate" in r.header and r.header["poDate"].raw]
    formats, n = infer_date_formats([d for d in dates if d])
    notes += n
    numbers = [c.raw for r in raws for ln in r.lines for f, c in ln.cells.items()
               if c.raw and f in ("quantity", "unitPrice", "amount")]
    seps, n = infer_separators(numbers)
    notes += n
    out = {**data, "normalization": {**seps, "dateFormats": formats}}
    dicts: dict[str, dict[str, Any]] = {}
    for fld in ("size", "colour"):
        seen = sorted({c.raw.strip() for r in raws for ln in r.lines
                       if (c := ln.cells.get(fld)) is not None and c.raw and c.raw.strip()})
        if seen:
            dicts[fld] = {v: {"value": v, "confirmed": False, "note": "bootstrap candidate"} for v in seen[:200]}
            notes.append(f"{len(seen)} {fld} value(s) from the samples added unconfirmed, as printed: confirm or map "
                         "each one (unconfirmed values are flagged in review)")
    if dicts:
        out["dictionaries"] = dicts
    return out, notes


def _totals_agree(data: dict[str, Any], samples: list[ParsedDocument]) -> int:
    """Samples whose line quantities add up exactly to the printed total (0 if the draft is invalid)."""
    from po_core.pipeline import rebuild

    if profile_problems(data):
        return 0
    p = validate_profile_data(data)
    n = 0
    for d in samples:
        o = rebuild(extract(d, p), p, None, test_mode=True)
        total = o.header.get("printedTotalQuantity")
        qtys = [ln.cells["quantity"].value for ln in o.lines if "quantity" in ln.cells]
        if total is not None and isinstance(total.value, Decimal) and o.lines and len(qtys) == len(o.lines) \
                and all(isinstance(q, Decimal) for q in qtys) and sum(qtys, Decimal(0)) == total.value:
            n += 1
    return n


def _try_samples(samples: list[ParsedDocument], data: dict[str, Any]) -> list[SampleResult]:
    """Run the draft over each sample in test mode (no master data: SKU checks are not evaluated)."""
    from po_core.pipeline import rebuild

    p = validate_profile_data(data)
    out = []
    for i, d in enumerate(samples, start=1):
        order = rebuild(extract(d, p), p, None, test_mode=True)
        issues = list(order.extraction_issues) + list(order.issues)
        out.append(SampleResult(index=i, lines=len(order.lines),
                                blocking=sorted({x.code for x in issues if x.blocking}),
                                warnings=sorted({x.code for x in issues if not x.blocking})))
    return out
