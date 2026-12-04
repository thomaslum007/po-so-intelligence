"""Order data model (§7): document header -> product groups -> line items, each cell with provenance.

Every value is stored as raw + normalized. Normalized values are ``str``, ``Decimal`` or ``date``;
never ``float``.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Provenance (§7.4)
# ---------------------------------------------------------------------------


class ExtractionMethod(StrEnum):
    NATIVE_PDF = "nativePdf"
    OCR = "ocr"
    PROFILE_RULE = "profileRule"
    LLM = "llm"
    MANUAL = "manual"
    DERIVED = "derived"  # computed from other cells (e.g. SKU key)


class BBox(_Model):
    """Page coordinates in PDF points, origin top-left (pdfplumber convention)."""

    x0: float
    top: float
    x1: float
    bottom: float


class Provenance(_Model):
    method: ExtractionMethod
    page: int | None = None  # 1-based
    bbox: BBox | None = None
    table_row: int | None = None
    column: str | None = None
    confidence: float | None = None  # only when the source gives a tested, calibrated score (§13.4)


class EditInfo(_Model):
    original_raw: str | None
    original_value: Any = None
    editor: str
    edited_at: datetime
    reason: str | None = None
    # "llm": the raw text came from an LLM proposal (§10.2) applied by ``editor``; it is normalized by the profile's
    # document rules like extracted text and always flagged for review.
    source: Literal["reviewer", "llm"] = "reviewer"
    llm_job_id: int | None = None


# ---------------------------------------------------------------------------
# Problems and issues
# ---------------------------------------------------------------------------


class Problem(_Model):
    """A normalization-level finding attached to a cell. The validation engine turns
    problems into ValidationIssues, applying profile policies for severity/blocking."""

    code: str
    detail: str
    data: dict[str, Any] = Field(default_factory=dict)


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ValidationIssue(_Model):
    code: str
    severity: Severity
    blocking: bool
    message: str
    field: str | None = None
    line_no: int | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    recommended_action: str | None = None


# ---------------------------------------------------------------------------
# Cells, header, lines
# ---------------------------------------------------------------------------


class Cell(_Model):
    raw: str | None = None
    value: str | Decimal | date | None = None
    rule: str | None = None  # normalization rule / dictionary entry applied
    problems: list[Problem] = Field(default_factory=list)
    provenance: Provenance | None = None
    edit: EditInfo | None = None

    @property
    def is_empty(self) -> bool:
        return self.raw is None or self.raw.strip() == ""


class DeliveryType(StrEnum):
    REQUIRED_BY = "requiredBy"
    ETD = "ETD"
    ETA = "ETA"
    SHIP_DATE = "shipDate"


class OrderHeader(_Model):
    # Keyed by header field key (poNumber, poDate, delivery, ..., printedTotalQuantity, extra fields)
    cells: dict[str, Cell] = Field(default_factory=dict)
    delivery_type: DeliveryType | None = None
    delivery_term: str | None = None  # set when the delivery requirement is not a date (§11.2)

    def get(self, key: str) -> Cell | None:
        return self.cells.get(key)


class ProductGroup(_Model):
    """§7.2: a description/specification shared by several variant rows (layout D)."""

    id: str
    product_code: str | None = None
    description: str
    fragments: list[Cell] = Field(default_factory=list)
    attributes: list[str] = Field(default_factory=list)


class ConversionStep(_Model):
    from_uom: str
    to_uom: str
    factor: str  # exact rational as "n/d" or integer string
    source: str  # e.g. "master:2038:v1" or "override:GLOBEX:2038:v1"


class ConversionTrace(_Model):
    from_uom: str
    to_uom: str
    steps: list[ConversionStep]
    result: str  # exact rational as string


class OrderLine(_Model):
    line_no: int
    key: str | None = None  # stable across corrections: "r<n>" = n-th line read from the document, "a<n>" = added
    source_row: int | None = None
    product_group_id: str | None = None
    # Keyed by line target (productCode, colour, size, quantity, uom, printedPackQty, ...)
    cells: dict[str, Cell] = Field(default_factory=dict)
    sku_key: str | None = None
    ordered_quantity: Decimal | None = None
    ordered_uom: str | None = None
    base_quantity: Decimal | None = None
    base_uom: str | None = None
    base_conversion: ConversionTrace | None = None

    def get(self, key: str) -> Cell | None:
        return self.cells.get(key)

    def value(self, key: str) -> Any:
        cell = self.cells.get(key)
        return None if cell is None else cell.value


class Order(_Model):
    customer_code: str
    profile_version: int
    profile_status: str
    document_hash: str | None = None
    header: OrderHeader
    product_groups: list[ProductGroup] = Field(default_factory=list)
    lines: list[OrderLine] = Field(default_factory=list)
    comments: list[Cell] = Field(default_factory=list)  # comment rows inside the table, raw text retained
    extraction_issues: list[ValidationIssue] = Field(default_factory=list)  # found while reading the document
    issues: list[ValidationIssue] = Field(default_factory=list)  # all issues after validation

    @property
    def has_blocking_issues(self) -> bool:
        return any(i.blocking for i in self.issues)


# ---------------------------------------------------------------------------
# Raw extraction output: what the extraction layer hands to normalization
# ---------------------------------------------------------------------------


class RawCell(_Model):
    raw: str | None
    provenance: Provenance | None = None


class RawLine(_Model):
    source_row: int | None = None
    product_group_id: str | None = None
    cells: dict[str, RawCell] = Field(default_factory=dict)  # keyed by LineField value


class RawOrder(_Model):
    document_hash: str | None = None
    source_name: str | None = None
    header: dict[str, RawCell] = Field(default_factory=dict)  # keyed by HeaderField / extra field key
    delivery_type: DeliveryType | None = None  # from a value prefix such as "ETD"
    product_groups: list[ProductGroup] = Field(default_factory=list)
    lines: list[RawLine] = Field(default_factory=list)
    comments: list[RawCell] = Field(default_factory=list)
    extraction_issues: list[ValidationIssue] = Field(default_factory=list)
