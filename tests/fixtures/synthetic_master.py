"""Synthetic product master in the docs/MASTER_DATA_FORMAT.md layout. Invented data plus the *illustrative* item 2038
figures from Blueprint §12.2 (not real pack factors)."""

from __future__ import annotations

from pathlib import Path

UOMS = [
    ("code", "category", "description", "base"),
    ("PCS", "count", "Piece", "Y"),
    ("BOX100", "count", "Box of 100 pieces", ""),
    ("BOX200", "count", "Box of 200 pieces", ""),
    ("CTN", "count", "Carton", ""),
    ("CASE", "count", "Case (not assumed equal to carton)", ""),
    ("PALLET", "count", "Pallet", ""),
    ("PAIR", "count", "Pair", ""),
    ("KG", "weight", "Kilogram", "Y"),
]
PRODUCTS = [
    ("product_code", "product_type", "description"),
    ("TC-100", "test", "Synthetic test glove A"),
    ("TC-200", "test", "Synthetic test glove B"),
    ("2038", "nitrile", "Illustrative item from Blueprint §12.2"),
]
VARIANTS = [
    ("sku_key", "product_code", "colour", "size", "sellable_uoms"),
    ("TC-100-S", "TC-100", "", "S", "PCS,CTN"),
    ("TC-100-M", "TC-100", "", "M", "PCS,CTN"),
    ("TC-200-L", "TC-200", "", "L", "PCS"),
    *[(f"2038-BLUE-{s}", "2038", "BLUE", s, "BOX100,CTN") for s in ("XS", "S", "M", "L", "XL")],
]
PACK_LEVELS = [
    ("item", "from_uom", "to_uom", "factor", "level_version", "effective_from", "effective_to"),
    ("TC-100", "CTN", "PCS", "1000", "", "", ""),
    ("2038", "BOX100", "PCS", "100", "", "", ""),
    ("2038", "CTN", "BOX100", "10", "", "", ""),
    ("2038", "PALLET", "CTN", "40", "", "", ""),
]
SHEETS = {"UOMs": UOMS, "Products": PRODUCTS, "Variants": VARIANTS, "PackLevels": PACK_LEVELS}
CSV_NAMES = {"UOMs": "uoms", "Products": "products", "Variants": "variants", "PackLevels": "pack_levels"}


def write_workbook(path: Path, sheets: dict[str, list[tuple]] | None = None) -> Path:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in (sheets or SHEETS).items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(list(r))
    wb.save(path)
    return path


def write_csv_dir(path: Path, sheets: dict[str, list[tuple]] | None = None) -> Path:
    import csv

    path.mkdir(parents=True, exist_ok=True)
    for name, rows in (sheets or SHEETS).items():
        with (path / f"{CSV_NAMES[name]}.csv").open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)
    return path
