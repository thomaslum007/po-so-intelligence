# Master data import format (synthetic, v1)

**Status:** synthetic. No real product master extract has been seen yet; this format will be adapted to the real
export when one arrives. Implemented in `po_core.masterdata` (§14.1, §12.1–12.2).

One import = one **master data version**. It is checked as a whole and can only be activated when it has no errors.
Activating a version replaces the previous active version; nothing is edited in place (§25 rule 9).

Accepted files:
- an **XLSX workbook** with the sheets below (sheet and column names are case-insensitive; extra columns are ignored), or
- a **folder of CSV files** (UTF-8, comma-separated) named `uoms.csv`, `products.csv`, `variants.csv`, `pack_levels.csv`.

Limits: 25 MB per file, 200,000 rows per sheet.

## Sheet `UOMs` (required)

| Column | Required | Meaning |
|---|---|---|
| `code` | yes | Internal UOM code, `A-Z 0-9 _`, up to 20 characters (`PCS`, `BOX100`, `CTN`) |
| `category` | yes | `count`, `weight`, `length` or `volume` |
| `description` | no | Free text |
| `base` | no | `Y` for the base UOM of its category (§12.5). Exactly one per category in use; `PCS` for count if none is marked |

## Sheet `Products` (required)

| Column | Required | Meaning |
|---|---|---|
| `product_code` | yes | Unique product code |
| `product_type` | no | e.g. glove type, used later for output policies |
| `description` | no | Free text |

## Sheet `Variants` (required)

| Column | Required | Meaning |
|---|---|---|
| `sku_key` | yes | Unique internal SKU key. Must match what the customer profile's `skuRule` composes (§14.2) |
| `product_code` | yes | Must exist in `Products` |
| `colour`, `size` | no | As used in the SKU |
| `sellable_uoms` | no | Comma-separated UOM codes the SKU may be ordered in (§13.2 sellable-UOM check) |

## Sheet `PackLevels` (required, may be empty)

`1 from_uom = factor to_uom` for one item (§12.2).

| Column | Required | Meaning |
|---|---|---|
| `item` | yes | A product code (applies to all its variants) or a SKU key |
| `from_uom`, `to_uom` | yes | Registered UOM codes, different from each other |
| `factor` | yes | Positive exact decimal. **Type it as text or a whole number**: Excel stores other numbers as binary floating point, which is refused (§25 rule 5) |
| `level_version` | no | Integer, default 1. When two rows give the same UOM pair for one item and both apply, the higher version wins |
| `effective_from`, `effective_to` | no | Dates (`YYYY-MM-DD` or an Excel date). `effective_to` is exclusive |

## Checks (errors block activation, warnings do not)

| Code | Level | Check |
|---|---|---|
| `MISSING_SHEET`, `MISSING_COLUMN` | error | Required sheet or column absent |
| `REQUIRED_VALUE_MISSING` | error | Required cell empty |
| `BAD_VALUE` | error | Wrong format (UOM code pattern, category, date, integer, factor not exact/positive) |
| `DUPLICATE_KEY` | error | Repeated UOM code, product code, SKU key, or identical pack level row |
| `UNKNOWN_UOM` | error | Pack level or sellable UOM not in `UOMs` |
| `UNKNOWN_PRODUCT` | error | Variant product or pack level item not found |
| `BASE_UOM` | error | No or several base UOMs for a category in use |
| `INCONSISTENT_CONVERSION` | error | Two conversion paths for one item give different factors (e.g. CTN→BOX100→PCS ≠ CTN→PCS) |
| `CROSS_CATEGORY_LEVEL` | warning | A pack level links two categories (e.g. CTN→KG); allowed only because it is item-specific (§12.1) |
| `UNUSED_PRODUCT` | warning | Product without variants |
| `TOO_MANY_ROWS` | error | Sheet exceeds the row limit |

Customer pack overrides (§12.3) are **not** part of the import: they are created per customer in the app and need
approval.
