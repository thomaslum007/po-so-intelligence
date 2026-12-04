"""Export templates and writers (§18).

A template is declarative JSON (validated by JSON Schema, §25 rule 6): which columns, from an allowlist of sources,
in which order, under which headings, with which output and rounding policy for quantities (§12.7, §12.8) and which
format. Rows are one per order line (header fields repeated). Nothing in a template is executed.

Quantity columns always produce a quantity **and** a UOM column (§25 rule 2). A conversion the policy cannot express
fails the whole export with the line named; no partial file is produced. Decimal places never round silently: a value
with more decimals than the column allows is a problem (rounding belongs to the rounding policy).
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic.alias_generators import to_camel

from po_core.uom.convert import Converter
from po_core.uom.output import OutputPolicy, Rounding, apply_output_policy

MAX_TEMPLATE_BYTES = 200_000

HEADER_SOURCES = ("poNumber", "poDate", "delivery", "deliveryType", "deliveryTerm", "destination", "paymentTerms",
                  "incoterm", "currency", "specialInstructions")
LINE_SOURCES = ("lineNo", "lineKey", "productCode", "productType", "productGroupDescription", "description", "colour",
                "size", "skuKey", "unitPrice", "priceUom", "amount", "barcode", "lineDeliveryDate", "notes")
META_SOURCES = ("customerCode", "documentId", "sourceFilename", "profileVersion", "approvalStatus", "approver",
                "approvedAt")
SOURCES = META_SOURCES + HEADER_SOURCES + LINE_SOURCES
DATE_SOURCES = frozenset({"poDate", "delivery", "lineDeliveryDate"})
DECIMAL_SOURCES = frozenset({"unitPrice", "amount"})

# Allowlisted date formats: template text is never passed to strftime.
DATE_FORMATS: dict[str, tuple[str, str]] = {  # name -> (strftime, Excel number format)
    "YYYY-MM-DD": ("%Y-%m-%d", "yyyy-mm-dd"),
    "DD/MM/YYYY": ("%d/%m/%Y", "dd/mm/yyyy"),
    "MM/DD/YYYY": ("%m/%d/%Y", "mm/dd/yyyy"),
    "DD.MM.YYYY": ("%d.%m.%Y", "dd.mm.yyyy"),
    "YYYYMMDD": ("%Y%m%d", "yyyymmdd"),
    "YYYY/MM/DD": ("%Y/%m/%d", "yyyy/mm/dd"),
}
DateFormat = Literal["YYYY-MM-DD", "DD/MM/YYYY", "MM/DD/YYYY", "DD.MM.YYYY", "YYYYMMDD", "YYYY/MM/DD"]
Heading = Annotated[str, Field(min_length=1, max_length=80)]
WATERMARK_HEADING = "WATERMARK"


class _T(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True, frozen=True)


class FieldColumn(_T):
    """A value copied from the order (header fields are repeated on every line row)."""

    type: Literal["field"]
    heading: Heading
    source: Literal[SOURCES]  # type: ignore[valid-type]
    date_format: DateFormat = "YYYY-MM-DD"  # for date sources
    decimal_places: Annotated[int, Field(ge=0, le=6)] | None = None  # for decimal sources; None = as read


class ConstantColumn(_T):
    type: Literal["constant"]
    heading: Heading
    value: Annotated[str, Field(max_length=200)]


class QuantityPolicy(_T):
    """§12.7 output policy + §12.8 rounding policy for one quantity column."""

    kind: Literal["asOrdered", "fixed", "base", "largestWhole"]
    uom: Annotated[str, Field(min_length=1, max_length=20)] | None = None
    allow_mixed: bool = False
    rounding: Rounding = Rounding.REJECT

    def output_policy(self) -> OutputPolicy:
        return OutputPolicy(kind=self.kind, uom=self.uom, allow_mixed=self.allow_mixed, rounding=self.rounding)

    @property
    def can_mix(self) -> bool:
        return (self.kind == "largestWhole" and self.allow_mixed) or self.rounding == Rounding.SPLIT


class QuantityColumn(_T):
    """Two output columns: the quantity and its UOM, always together."""

    type: Literal["quantity"]
    heading: Heading
    uom_heading: Heading
    policy: QuantityPolicy
    decimal_places: Annotated[int, Field(ge=0, le=6)] = 0


Column = Annotated[FieldColumn | ConstantColumn | QuantityColumn, Field(discriminator="type")]


class CsvOptions(_T):
    delimiter: Literal[",", ";", "\t", "|"] = ","
    bom: bool = True  # UTF-8 with BOM so Excel detects the encoding


class ExportTemplate(_T):
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
    description: Annotated[str, Field(max_length=500)] = ""
    format: Literal["csv", "xlsx", "json"]
    row_grain: Literal["line"] = "line"
    # A quantity column whose policy may give several pack levels ("50 CTN + 3 BOX"): "reject" fails the export,
    # "splitRows" writes one row per part (same line data, partNo 1..n). At most one column may do this.
    mixed_quantities: Literal["reject", "splitRows"] = "reject"
    include_header_row: bool = True
    sheet_name: Annotated[str, Field(pattern=r"^[^\[\]:*?/\\]{1,31}$")] = "Orders"
    csv: CsvOptions = CsvOptions()
    columns: Annotated[list[Column], Field(min_length=1, max_length=100)]

    @model_validator(mode="after")
    def _check(self) -> ExportTemplate:
        heads: list[str] = []
        for c in self.columns:
            heads += [c.heading, c.uom_heading] if isinstance(c, QuantityColumn) else [c.heading]
        dup = sorted({h for h in heads if heads.count(h) > 1})
        if dup:
            raise ValueError(f"duplicate column headings: {', '.join(dup)}")
        if WATERMARK_HEADING in heads:
            raise ValueError(f"heading {WATERMARK_HEADING} is reserved for test exports")
        mixing = [c.heading for c in self.columns if isinstance(c, QuantityColumn) and c.policy.can_mix]
        if mixing and self.mixed_quantities == "reject":
            raise ValueError(f"column {mixing[0]} allows mixed pack levels; set mixedQuantities to splitRows")
        if len(mixing) > 1:
            raise ValueError("at most one quantity column may allow mixed pack levels")
        for c in self.columns:
            if isinstance(c, QuantityColumn) and c.policy.kind == "fixed" and not c.policy.uom:
                raise ValueError(f"column {c.heading}: a fixed policy needs a uom")
            if isinstance(c, QuantityColumn) and c.policy.kind != "fixed" and c.policy.uom:
                raise ValueError(f"column {c.heading}: uom is only for a fixed policy")
        return self

    @property
    def extension(self) -> str:
        return self.format


def template_json_schema() -> dict[str, Any]:
    schema = ExportTemplate.model_json_schema(by_alias=True, mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "PO/SO Intelligence export template"
    return schema


def template_problems(data: Any, limit: int = 100) -> list[dict[str, str]]:
    """Every problem as ``{"path", "message"}``; empty when valid. Schema first, then the cross-field rules."""
    if not isinstance(data, dict):
        return [{"path": "", "message": "a template must be a JSON object"}]
    out = [{"path": "/" + "/".join(str(p) for p in e.absolute_path), "message": e.message}
           for e in sorted(jsonschema.Draft202012Validator(template_json_schema()).iter_errors(data),
                           key=lambda e: list(map(str, e.absolute_path)))]
    if not out:
        try:
            ExportTemplate.model_validate(data)
        except ValidationError as e:
            out = [{"path": "/" + "/".join(str(p) for p in err["loc"]), "message": err["msg"]} for err in e.errors()]
    return out[:limit]


def load_template(data: dict[str, Any]) -> ExportTemplate:
    jsonschema.Draft202012Validator(template_json_schema()).validate(data)
    return ExportTemplate.model_validate(data)


# ---------------------------------------------------------------------------
# Input records: the approved order data, assembled by the caller (the server reads it from the decided revision)
# ---------------------------------------------------------------------------


class ExportLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_no: int
    key: str | None = None
    sku_key: str | None = None
    ordered_quantity: Decimal | None = None
    ordered_uom: str | None = None
    product_group_description: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)  # normalized cell values by line field


class ExportRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: int
    source_filename: str
    customer_code: str
    profile_version: int
    approval_status: str
    approver: str | None = None
    approved_at: str | None = None
    header: dict[str, Any] = Field(default_factory=dict)  # normalized header values by header field
    delivery_type: str | None = None
    delivery_term: str | None = None
    lines: list[ExportLine]


@dataclass(frozen=True)
class ExportProblem:
    document_id: int
    line_no: int | None
    column: str | None
    code: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"document_id": self.document_id, "line_no": self.line_no, "column": self.column, "code": self.code,
                "message": self.message}


class ExportFailed(Exception):
    def __init__(self, problems: Sequence[ExportProblem]):
        self.problems = list(problems)
        super().__init__(f"{len(self.problems)} problem(s); first: {self.problems[0].message}")


@dataclass
class Table:
    """Typed output cells. Values: str, Decimal, date, int or None. ``kinds`` drive formatting per column."""

    headings: list[str]
    kinds: list[str]  # "text" | "number" | "date"
    formats: list[str | None]  # date format name or decimal places as str
    rows: list[list[Any]] = field(default_factory=list)
    watermark: str | None = None

    def add(self, heading: str, kind: str, fmt: str | None) -> None:
        self.headings.append(heading)
        self.kinds.append(kind)
        self.formats.append(fmt)


# ---------------------------------------------------------------------------
# Row building
# ---------------------------------------------------------------------------


def _as_date(v: Any) -> date | None:
    if v is None or isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        return None


def _as_decimal(v: Any) -> Decimal | None:
    if v is None or isinstance(v, Decimal):
        return v
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _places(v: Decimal, places: int | None) -> Decimal | None:
    """Fixed decimal places without rounding: None if the value needs more places than allowed."""
    if places is None:
        return v
    q = v.quantize(Decimal(1).scaleb(-places))
    return q if q == v else None


def _field_value(src: str, rec: ExportRecord, ln: ExportLine) -> Any:
    match src:
        case "customerCode":
            return rec.customer_code
        case "documentId":
            return rec.document_id
        case "sourceFilename":
            return rec.source_filename
        case "profileVersion":
            return rec.profile_version
        case "approvalStatus":
            return rec.approval_status
        case "approver":
            return rec.approver
        case "approvedAt":
            return rec.approved_at
        case "deliveryType":
            return rec.delivery_type
        case "deliveryTerm":
            return rec.delivery_term
        case "delivery":
            return None if rec.delivery_term else rec.header.get("delivery")
        case "lineNo":
            return ln.line_no
        case "lineKey":
            return ln.key
        case "skuKey":
            return ln.sku_key
        case "productGroupDescription":
            return ln.product_group_description
    return rec.header.get(src) if src in HEADER_SOURCES else ln.values.get(src)


def _columns(template: ExportTemplate, watermark: str | None) -> Table:
    t = Table(headings=[], kinds=[], formats=[], watermark=watermark)
    if watermark:
        t.add(WATERMARK_HEADING, "text", None)
    for c in template.columns:
        if isinstance(c, QuantityColumn):
            t.add(c.heading, "number", str(c.decimal_places))
            t.add(c.uom_heading, "text", None)
        elif isinstance(c, ConstantColumn):
            t.add(c.heading, "text", None)
        elif c.source in DATE_SOURCES:
            t.add(c.heading, "date", c.date_format)
        elif c.source in DECIMAL_SOURCES or c.source in ("documentId", "lineNo", "profileVersion"):
            places = c.decimal_places if c.source in DECIMAL_SOURCES else 0
            t.add(c.heading, "number", None if places is None else str(places))
        else:
            t.add(c.heading, "text", None)
    return t


def build_table(template: ExportTemplate, records: Sequence[ExportRecord],
                converter_for: Callable[[ExportRecord], Converter | None], *,
                watermark: str | None = None) -> Table:
    """All rows, or ExportFailed with every problem found (nothing partial). ``converter_for`` gives the converter
    built from the master data version recorded at approval (None when the order had no master data)."""
    table = _columns(template, watermark)
    problems: list[ExportProblem] = []
    for rec in records:
        conv = converter_for(rec)
        for ln in rec.lines:
            def bad(column: str | None, code: str, msg: str, _rec=rec, _ln=ln) -> None:
                problems.append(ExportProblem(_rec.document_id, _ln.line_no, column, code, msg))

            row: list[Any] = [watermark] if watermark else []
            mixed: tuple[int, list[tuple[Decimal, str]]] | None = None
            for c in template.columns:
                if isinstance(c, ConstantColumn):
                    row.append(c.value)
                elif isinstance(c, FieldColumn):
                    v = _field_value(c.source, rec, ln)
                    if v is None or v == "":
                        row.append(None)
                    elif c.source in DATE_SOURCES:
                        d = _as_date(v)
                        if d is None:
                            bad(c.heading, "EXPORT_NOT_A_DATE", f"{c.heading}: '{v}' is not a date")
                        row.append(d)
                    elif c.source in DECIMAL_SOURCES:
                        d = _as_decimal(v)
                        p = None if d is None else _places(d, c.decimal_places)
                        if p is None:
                            bad(c.heading, "EXPORT_DECIMAL_PLACES",
                                f"{c.heading}: {v} does not fit {c.decimal_places} decimal place(s)")
                        row.append(p)
                    elif isinstance(v, int):
                        row.append(v)
                    else:
                        row.append(str(v))
                else:
                    parts = _quantity(c, rec, ln, conv, bad)
                    if parts is None:
                        row += [None, None]
                    elif len(parts) == 1:
                        row += list(parts[0])
                    else:
                        mixed = (len(row), parts)
                        row += [None, None]
            if mixed is None:
                table.rows.append(row)
            else:
                at, parts = mixed
                for q, u in parts:
                    r = list(row)
                    r[at], r[at + 1] = q, u
                    table.rows.append(r)
    if problems:
        raise ExportFailed(problems)
    return table


def _quantity(c: QuantityColumn, rec: ExportRecord, ln: ExportLine, conv: Converter | None,
              bad: Callable[[str | None, str, str], None]) -> list[tuple[Decimal, str]] | None:
    if ln.ordered_quantity is None or not ln.ordered_uom:
        bad(c.heading, "EXPORT_QUANTITY_MISSING", f"{c.heading}: the line has no quantity and UOM")
        return None
    if c.policy.kind == "asOrdered":
        parts = [(ln.ordered_quantity, ln.ordered_uom)]
    elif conv is None:
        bad(c.heading, "EXPORT_NO_MASTER_DATA",
            f"{c.heading}: converting needs master data, and none was recorded when the order was approved")
        return None
    else:
        items = [k for k in (ln.values.get("productCode"), ln.sku_key) if k]
        try:
            res = apply_output_policy(ln.ordered_quantity, ln.ordered_uom, items, c.policy.output_policy(), conv)
        except (KeyError, ValueError) as e:  # unknown UOM in the registry
            bad(c.heading, "EXPORT_CONVERSION", f"{c.heading}: {e}")
            return None
        if res.value is None:
            for p in res.problems:
                bad(c.heading, p.code, f"{c.heading}: {p.detail}")
            return None
        parts = [(p.quantity, p.uom) for p in res.value]
    out = []
    for q, u in parts:
        fixed = _places(q, c.decimal_places)
        if fixed is None:
            bad(c.heading, "EXPORT_DECIMAL_PLACES",
                f"{c.heading}: {q} {u} does not fit {c.decimal_places} decimal place(s); set a rounding policy")
            return None
        out.append((fixed, u))
    return out


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_XLSX_ILLEGAL = re.compile(r"[\000-\010\013\014\016-\037]")


def _text_safe(s: str) -> str:
    """CSV: text that a spreadsheet would treat as a formula gets a leading apostrophe (OWASP CSV injection)."""
    return "'" + s if s.startswith(_FORMULA_START) else s


def _plain(v: Any, kind: str, fmt: str | None) -> str:
    if v is None:
        return ""
    if kind == "date":
        return v.strftime(DATE_FORMATS[fmt or "YYYY-MM-DD"][0])
    if kind == "number":
        return str(v) if isinstance(v, int) else format(v, "f")
    return _text_safe(str(v))


def write_csv(t: Table, opts: CsvOptions, include_header: bool = True) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, delimiter=opts.delimiter, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    if include_header:
        w.writerow([_text_safe(h) for h in t.headings])
    for row in t.rows:
        w.writerow([_plain(v, k, f) for v, k, f in zip(row, t.kinds, t.formats, strict=True)])
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if opts.bom else data


def write_json(t: Table, template: ExportTemplate) -> bytes:
    def val(v: Any, kind: str) -> Any:
        if v is None or isinstance(v, int):
            return v
        if kind == "date":
            return v.isoformat()
        if kind == "number":
            return format(v, "f")  # decimals as strings: exact
        return str(v)

    doc = {"template": template.name, "watermark": t.watermark, "columns": t.headings,
           "rows": [{h: val(v, k) for h, v, k in zip(t.headings, row, t.kinds, strict=True)} for row in t.rows]}
    return (json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def write_xlsx(t: Table, template: ExportTemplate) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = ("TEST - NOT APPROVED" if t.watermark else template.sheet_name)[:31]
    r0 = 1
    if template.include_header_row:
        for j, h in enumerate(t.headings, 1):
            cell = ws.cell(row=1, column=j)
            cell.value = _XLSX_ILLEGAL.sub("�", h)
            cell.data_type = "s"
            cell.font = Font(bold=True)
        ws.freeze_panes = "A2"
        r0 = 2
    for i, row in enumerate(t.rows):
        for j, (v, kind, fmt) in enumerate(zip(row, t.kinds, t.formats, strict=True), 1):
            if v is None:
                continue
            cell = ws.cell(row=r0 + i, column=j)
            if kind == "date":
                cell.value = v
                cell.number_format = DATE_FORMATS[fmt or "YYYY-MM-DD"][1]
            elif kind == "number":
                cell.value = v
                places = int(fmt) if fmt is not None else None
                cell.number_format = "0" if places == 0 else ("0." + "0" * places if places else "General")
            else:
                # Codes stay text (leading zeros, long numbers); a value starting with "=" is never a formula.
                cell.value = _XLSX_ILLEGAL.sub("�", str(v))
                cell.data_type = "s"
                cell.number_format = "@"
    for j, h in enumerate(t.headings, 1):
        ws.column_dimensions[ws.cell(row=1, column=j).column_letter].width = max(10, min(40, len(h) + 4))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def render(template: ExportTemplate, t: Table) -> bytes:
    if template.format == "csv":
        return write_csv(t, template.csv, template.include_header_row)
    if template.format == "json":
        return write_json(t, template)
    return write_xlsx(t, template)


MEDIA_TYPES = {"csv": "text/csv; charset=utf-8", "json": "application/json",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def exported_at() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
