"""Customer profile (§8). Declarative only: no field here is ever executed or evaluated (§8.3).

This pydantic model is the single source of truth; the JSON Schema in
``profiles/profile.schema.json`` is generated from it (see ``po_core.profiles.loader``).
"""

from __future__ import annotations

import re
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

from po_core.profiles import safe_regex

MAX_REGEX_LEN = 200
MAX_TEXT_LEN = 200

ShortText = Annotated[str, Field(min_length=1, max_length=MAX_TEXT_LEN)]


class _P(BaseModel):
    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True, frozen=True
    )


# ---------------------------------------------------------------------------
# Enumerations: the allowlists
# ---------------------------------------------------------------------------


class ProfileStatus(StrEnum):
    DRAFT = "draft"
    TESTING = "testing"
    PENDING_APPROVAL = "pendingApproval"
    APPROVED = "approved"
    RETIRED = "retired"


class HeaderField(StrEnum):
    PO_NUMBER = "poNumber"
    PO_DATE = "poDate"
    DELIVERY = "delivery"
    DESTINATION = "destination"
    PAYMENT_TERMS = "paymentTerms"
    INCOTERM = "incoterm"
    CURRENCY = "currency"
    SPECIAL_INSTRUCTIONS = "specialInstructions"
    PRINTED_TOTAL_QUANTITY = "printedTotalQuantity"
    PRINTED_TOTAL_PACKAGES = "printedTotalPackages"
    PRINTED_TOTAL_AMOUNT = "printedTotalAmount"
    PRINTED_LINE_COUNT = "printedLineCount"


class HeaderStrategy(StrEnum):
    LABEL_RIGHT = "labelRight"
    LABEL_BELOW = "labelBelow"
    REGION = "region"
    REGEX = "regex"
    TOTAL_ROW = "totalRow"  # value taken from the line table's total row


class FieldType(StrEnum):
    STRING = "string"
    TEXT = "text"
    DATE = "date"
    DATE_OR_TERM = "dateOrTerm"
    DECIMAL = "decimal"
    INTEGER = "integer"


class LineField(StrEnum):
    PRODUCT_CODE = "productCode"
    PRODUCT_TYPE = "productType"
    DESCRIPTION = "description"
    DESCRIPTION_FRAGMENT = "descriptionFragment"
    COLOUR = "colour"
    SIZE = "size"
    QUANTITY = "quantity"
    UOM = "uom"
    QUANTITY_WITH_UOM = "quantityWithUom"
    UNIT_PRICE = "unitPrice"
    PRICE_UOM = "priceUom"
    AMOUNT = "amount"
    PRINTED_PACK_QTY = "printedPackQty"
    PRINTED_PACKAGE_COUNT = "printedPackageCount"
    ROW_TOTAL = "rowTotal"
    BARCODE = "barcode"
    LINE_DELIVERY_DATE = "lineDeliveryDate"
    NOTES = "notes"
    IGNORE = "ignore"


NUMERIC_LINE_FIELDS = frozenset(
    {
        LineField.QUANTITY,
        LineField.UNIT_PRICE,
        LineField.AMOUNT,
        LineField.PRINTED_PACK_QTY,
        LineField.PRINTED_PACKAGE_COUNT,
        LineField.ROW_TOTAL,
    }
)


class Layout(StrEnum):
    ROW_PER_VARIANT = "rowPerVariant"  # A
    SIZE_MATRIX = "sizeMatrix"  # B
    GROUPED = "grouped"  # C
    VARIANT_ROWS_WITH_CONTINUED_DESCRIPTION = "variantRowsWithContinuedDescription"  # D


class UnitColumnMeaning(StrEnum):
    QUANTITY = "quantity"
    PRICE = "price"
    QUANTITY_AND_PRICE = "quantityAndPrice"


class UomSource(StrEnum):
    COLUMN = "column"
    EMBEDDED_IN_QUANTITY = "embeddedInQuantity"
    HEADER_STATEMENT = "headerStatement"
    CUSTOMER_DEFAULT = "customerDefault"


# Policies (§8.2, §27) — enumerated values only.
ZeroQuantityPolicy = Literal["keep", "flag", "block", "drop"]
ZeroPricePolicy = Literal["allow", "flag", "block"]
UnknownValuePolicy = Literal["warn", "block"]
DuplicateSkuPolicy = Literal["allow", "warn", "block"]
NonDateTermPolicy = Literal["allow", "warn", "block"]
OcrSkuMasterPolicy = Literal["warn", "block"]


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


class Identification(_P):
    letterhead_text: list[ShortText] = Field(default_factory=list)
    address_fragments: list[ShortText] = Field(default_factory=list)
    sender_patterns: list[ShortText] = Field(default_factory=list)


class Region(_P):
    page: int = Field(ge=1)
    x0: float
    top: float
    x1: float
    bottom: float


class HeaderFieldRule(_P):
    aliases: list[ShortText] = Field(default_factory=list)
    strategy: HeaderStrategy = HeaderStrategy.LABEL_RIGHT
    type: FieldType = FieldType.STRING
    required: bool = False
    formats: list[ShortText] | None = None  # date formats; falls back to normalization.dateFormats
    two_digit_year: Literal["20YY", "19YY"] | None = None
    delivery_type: Literal["requiredBy", "ETD", "ETA", "shipDate"] | None = None
    regex: Annotated[str, Field(max_length=MAX_REGEX_LEN)] | None = None  # named group 'value' if present
    region: Region | None = None
    total_column: LineField | None = None  # strategy totalRow: which line column's total to read
    # Value prefixes that carry meaning, e.g. "SHIPMENT: ETD Shortest Delivery Time" -> {"ETD": "ETD"}
    # strips "ETD" from the value and records delivery type ETD.
    value_prefixes: dict[ShortText, Literal["requiredBy", "ETD", "ETA", "shipDate"]] = Field(default_factory=dict)
    multiline: bool = False  # continue on following lines that are indented under the value

    @field_validator("regex")
    @classmethod
    def _regex_compiles(cls, v: str | None) -> str | None:
        if v is not None:
            safe_regex.check(v)
        return v

    @model_validator(mode="after")
    def _strategy_requirements(self) -> HeaderFieldRule:
        if self.strategy == HeaderStrategy.REGEX and not self.regex:
            raise ValueError("strategy regex requires 'regex'")
        if self.strategy == HeaderStrategy.REGION and not self.region:
            raise ValueError("strategy region requires 'region'")
        if self.strategy == HeaderStrategy.TOTAL_ROW and not self.total_column:
            raise ValueError("strategy totalRow requires 'totalColumn'")
        if self.strategy in (HeaderStrategy.LABEL_RIGHT, HeaderStrategy.LABEL_BELOW) and not self.aliases:
            raise ValueError(f"strategy {self.strategy} requires at least one alias")
        return self


class RowRules(_P):
    total_row_keywords: list[ShortText] = Field(default_factory=list)
    charge_row_keywords: list[ShortText] = Field(default_factory=list)
    stop_keywords: list[ShortText] = Field(default_factory=list)  # a row starting with one ends the table
    stop_after_total: bool = True  # the total row ends the *data* rows...
    # ...but rows between the total and the next stop keyword are never silently dropped:
    after_total_rows: Literal["block", "warn"] = "block"
    description_only_rows: Literal["comment", "continuation"] = "comment"
    # If set, a row is a data row only when one of these fields is filled; other rows with text are
    # handled like description-only rows (e.g. a layout with the description on the row below the quantity).
    data_requires: list[LineField] = Field(default_factory=list)
    skip_blank_rows: bool = True


class DeriveRule(_P):
    """Declarative split/extract: take ``target`` from ``source`` text with a regex (named group 'value').
    Applied to the original cell text, after continuation lines are merged. Never overwrites a value
    read from the target's own column unless target == source."""

    source: LineField
    target: LineField
    regex: Annotated[str, Field(max_length=MAX_REGEX_LEN)]

    @field_validator("regex")
    @classmethod
    def _has_value_group(cls, v: str) -> str:
        if "value" not in re.compile(safe_regex.check(v)).groupindex:
            raise ValueError("derive regex needs a named group 'value'")
        return v


class ColumnBoundary(_P):
    header: ShortText
    x0: float
    x1: float


class LineTable(_P):
    layout: Layout
    header_anchors: list[ShortText] = Field(min_length=1)
    # Header labels that wrap onto rows above/below the anchor row ("Unit Price Per Case / (USD) CIF").
    header_rows_above: int = Field(default=0, ge=0, le=3)
    header_rows_below: int = Field(default=0, ge=0, le=3)
    columns: dict[ShortText, LineField]
    size_columns: dict[ShortText, ShortText] | None = None  # layout B: column header -> raw size
    column_boundaries: list[ColumnBoundary] | None = None
    unit_column_meaning: UnitColumnMeaning | None = None
    row_rules: RowRules = Field(default_factory=RowRules)
    # Layout D: description fragments that may be per-size attributes (e.g. weight "(M6.2±0.2g)").
    # Until the meaning is stated, matching fragments are flagged for review (§9 layout D, §27 #7).
    size_attribute_patterns: list[Annotated[str, Field(max_length=MAX_REGEX_LEN)]] = Field(default_factory=list)
    size_attribute_meaning: Literal["productSpec", "perSizeAttribute"] | None = None
    derive: list[DeriveRule] = Field(default_factory=list)

    @field_validator("size_attribute_patterns")
    @classmethod
    def _patterns_compile(cls, v: list[str]) -> list[str]:
        for p in v:
            safe_regex.check(p)
        return v

    @model_validator(mode="after")
    def _layout_requirements(self) -> LineTable:
        if self.layout == Layout.SIZE_MATRIX and not self.size_columns:
            raise ValueError("layout sizeMatrix requires sizeColumns")
        if LineField.UOM in self.columns.values() and self.unit_column_meaning is None:
            raise ValueError("a UOM column is mapped: unitColumnMeaning must be stated (§12.4)")
        return self


class CodeTransform(_P):
    strip_prefix: list[ShortText] = Field(default_factory=list)
    strip_suffix: list[ShortText] = Field(default_factory=list)
    case: Literal["upper", "lower", "none"] = "none"
    remove_whitespace: bool = False
    zero_pad: int | None = Field(default=None, ge=1, le=40)


class Normalization(_P):
    decimal_separator: Literal[".", ","] | None = None
    thousands_separator: Literal[",", ".", " ", "'"] | None = None
    strip_symbols: list[Annotated[str, Field(min_length=1, max_length=5)]] = Field(default_factory=list)
    strip_insignificant_decimals: bool = False
    date_formats: list[ShortText] = Field(default_factory=list)
    two_digit_year: Literal["20YY", "19YY"] | None = None
    product_code: CodeTransform = Field(default_factory=CodeTransform)

    @model_validator(mode="after")
    def _separators_differ(self) -> Normalization:
        if self.decimal_separator is not None and self.decimal_separator == self.thousands_separator:
            raise ValueError("decimalSeparator and thousandsSeparator must differ")
        return self


class DictEntry(_P):
    """A dictionary value that is not yet business-confirmed (e.g. LL -> XL pending §27 #6).
    Lookups that hit an unconfirmed entry raise a review issue."""

    value: ShortText
    confirmed: bool = False
    note: ShortText | None = None


DictValue = ShortText | DictEntry


class Dictionaries(_P):
    case_sensitive: bool = False
    colour: dict[ShortText, DictValue] = Field(default_factory=dict)
    size: dict[ShortText, DictValue] = Field(default_factory=dict)
    uom: dict[ShortText, DictValue] = Field(default_factory=dict)
    delivery_term: dict[ShortText, DictValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _no_key_collisions(self) -> Dictionaries:
        for name in ("colour", "size", "uom", "delivery_term"):
            seen: dict[str, str] = {}
            for key in getattr(self, name):
                k = " ".join(key.split())
                k = k if self.case_sensitive else k.casefold()
                if k in seen:
                    raise ValueError(f"dictionary {name}: keys {seen[k]!r} and {key!r} collide")
                seen[k] = key
        return self


class Policies(_P):
    zero_quantity: ZeroQuantityPolicy = "flag"
    zero_price: ZeroPricePolicy = "flag"
    unknown_dictionary_value: UnknownValuePolicy = "block"
    duplicate_sku_on_po: DuplicateSkuPolicy = "warn"
    non_date_delivery_term: NonDateTermPolicy = "warn"
    # Lines read by OCR: the SKU must be verified against loaded master data (step 0.9 finding B3: an
    # I->1 misread passed every arithmetic check). "block" stops the order if master data is missing,
    # a SKU cannot be composed, or it is not in the master.
    ocr_sku_master: OcrSkuMasterPolicy = "block"


SKU_PLACEHOLDERS = frozenset({"productCode", "productType", "colour", "size"})


class SkuRule(_P):
    template: ShortText = "{productCode}-{colour}-{size}"

    @field_validator("template")
    @classmethod
    def _placeholders_allowed(cls, v: str) -> str:
        used = set(re.findall(r"\{([^{}]*)\}", v))
        if not used:
            raise ValueError("SKU template needs at least one placeholder")
        bad = used - SKU_PLACEHOLDERS
        if bad:
            raise ValueError(f"unknown SKU placeholders {sorted(bad)}; allowed {sorted(SKU_PLACEHOLDERS)}")
        return v


# ---------------------------------------------------------------------------
# Validation checks (§13). An allowlisted, discriminated set — never expression strings.
# ---------------------------------------------------------------------------


class _Check(_P):
    blocking: bool = True


class RowArithmeticCheck(_Check):
    """product(factors) * constant == result, per line. E.g. packQty * packageCount == quantity, or
    printedPackageCount * 50 == quantity when the pack size is printed once in the header ("50PRS/CTN")."""

    type: Literal["rowArithmetic"]
    factors: list[LineField] = Field(min_length=1, max_length=2)
    constant: Decimal | None = Field(default=None, gt=0)
    result: LineField

    @model_validator(mode="after")
    def _two_terms(self) -> RowArithmeticCheck:
        if len(self.factors) + (self.constant is not None) != 2:
            raise ValueError("rowArithmetic needs exactly two terms: two factors, or one factor and a constant")
        return self


class ColumnTotalCheck(_Check):
    """Sum of a line field equals a printed header total.
    compareIn 'asWritten' sums the document's own numbers (detects wrong-column extraction);
    'base' sums base-UOM quantities (use when lines mix UOMs)."""

    type: Literal["columnTotal"]
    field: LineField
    printed_total: HeaderField
    compare_in: Literal["asWritten", "base"] = "asWritten"
    blank_as_zero: bool = False  # e.g. Globex leaves 'ctn Q'TY' blank on zero-quantity rows


class MatrixRowTotalCheck(_Check):
    type: Literal["matrixRowTotal"]


class PriceArithmeticCheck(_Check):
    type: Literal["priceArithmetic"]


class LineCountCheck(_Check):
    type: Literal["lineCount"]


class PackConsistencyCheck(_Check):
    """Printed pack quantity (ordered-UOM units per packUom) must match master data / override."""

    type: Literal["packConsistency"]
    pack_uom: ShortText
    printed_field: LineField = LineField.PRINTED_PACK_QTY
    blocking: bool = False


class SkuMasterCheck(_Check):
    type: Literal["skuMaster"]


class SellableUomCheck(_Check):
    type: Literal["sellableUom"]


Check = Annotated[
    RowArithmeticCheck
    | ColumnTotalCheck
    | MatrixRowTotalCheck
    | PriceArithmeticCheck
    | LineCountCheck
    | PackConsistencyCheck
    | SkuMasterCheck
    | SellableUomCheck,
    Field(discriminator="type"),
]


class ValidationConfig(_P):
    required_line_fields: list[LineField] = Field(
        default_factory=lambda: [LineField.PRODUCT_CODE, LineField.QUANTITY, LineField.UOM]
    )
    checks: list[Check] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


class Profile(_P):
    schema_version: Literal[1] = 1
    customer_code: Annotated[str, Field(pattern=r"^[A-Z0-9_\-]{1,40}$")]
    customer_name: ShortText
    profile_version: int = Field(ge=1)
    status: ProfileStatus = ProfileStatus.DRAFT
    identification: Identification = Field(default_factory=Identification)
    header: dict[HeaderField, HeaderFieldRule] = Field(default_factory=dict)
    extra_fields: dict[Annotated[str, Field(pattern=r"^[a-z][A-Za-z0-9]{0,39}$")], HeaderFieldRule] = Field(
        default_factory=dict
    )
    line_table: LineTable
    normalization: Normalization = Field(default_factory=Normalization)
    dictionaries: Dictionaries = Field(default_factory=Dictionaries)
    uom_source: list[UomSource] = Field(default_factory=lambda: [UomSource.COLUMN])
    default_uom: ShortText | None = None
    sku_rule: SkuRule = Field(default_factory=SkuRule)
    policies: Policies = Field(default_factory=Policies)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)
    notes: Annotated[str, Field(max_length=2000)] | None = None

    @model_validator(mode="after")
    def _default_uom_when_needed(self) -> Profile:
        if UomSource.CUSTOMER_DEFAULT in self.uom_source and not self.default_uom:
            raise ValueError("uomSource includes customerDefault but defaultUom is not set")
        return self
