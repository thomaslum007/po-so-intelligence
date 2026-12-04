"""Product master import (§14.1): XLSX workbook or CSV folder → ``MasterData`` plus row-level problems.

Format and checks: docs/MASTER_DATA_FORMAT.md. Deterministic and strict: anything ambiguous is a problem, never a
guess. Factors are exact decimals; binary floats from spreadsheets are refused unless they are whole numbers.
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from po_core.uom.masterdata import MasterData, PackLevel, Product, UomDef, UomRegistry, Variant

MAX_ROWS = 200_000
MAX_FILE_BYTES = 25 * 1024 * 1024
CATEGORIES = ("count", "weight", "length", "volume")
UOM_RE = re.compile(r"^[A-Z0-9_]{1,20}$")

SHEETS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # sheet: (required columns, optional columns)
    "uoms": (("code", "category"), ("description", "base")),
    "products": (("product_code",), ("product_type", "description")),
    "variants": (("sku_key", "product_code"), ("colour", "size", "sellable_uoms")),
    "pack_levels": (("item", "from_uom", "to_uom", "factor"), ("level_version", "effective_from", "effective_to")),
}
_SHEET_ALIASES = {"uoms": "uoms", "products": "products", "variants": "variants", "packlevels": "pack_levels",
                  "pack_levels": "pack_levels"}

Row = dict[str, Any]


@dataclass(frozen=True)
class ImportProblem:
    level: Literal["error", "warning"]
    code: str
    message: str
    sheet: str | None = None
    row: int | None = None  # 1-based spreadsheet row (header is row 1)
    column: str | None = None


@dataclass
class MasterImport:
    source: str
    master: MasterData | None
    problems: list[ImportProblem] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def errors(self) -> list[ImportProblem]:
        return [p for p in self.problems if p.level == "error"]

    @property
    def ok(self) -> bool:
        return self.master is not None and not self.errors


# ---------------------------------------------------------------------------
# Readers: produce {sheet: [(row_no, {column: value})]}
# ---------------------------------------------------------------------------

Tables = dict[str, list[tuple[int, Row]]]


def _norm_header(h: Any) -> str:
    return re.sub(r"\s+", "_", str(h or "").strip().lower())


def read_workbook(path: str | Path) -> tuple[Tables, list[ImportProblem]]:
    import openpyxl  # MIT; uses defusedxml when installed (XML attack protection)

    p = Path(path)
    if p.stat().st_size > MAX_FILE_BYTES:
        return {}, [ImportProblem("error", "FILE_TOO_LARGE", f"file is larger than {MAX_FILE_BYTES} bytes")]
    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    tables: Tables = {}
    problems: list[ImportProblem] = []
    try:
        for ws in wb.worksheets:
            key = _SHEET_ALIASES.get(re.sub(r"[\s_]", "", ws.title.strip().lower()))
            if key is None:
                continue
            rows = ws.iter_rows(values_only=True)
            header = next(rows, None)
            if header is None:
                tables[key] = []
                continue
            cols = [_norm_header(h) for h in header]
            out: list[tuple[int, Row]] = []
            for n, values in enumerate(rows, start=2):
                if n - 1 > MAX_ROWS:
                    problems.append(ImportProblem("error", "TOO_MANY_ROWS", f"more than {MAX_ROWS} rows", key))
                    break
                if values is None or all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
                    continue
                out.append((n, {c: v for c, v in zip(cols, values, strict=False) if c}))
            tables[key] = out
    finally:
        wb.close()
    return tables, problems


def read_csv_dir(path: str | Path) -> tuple[Tables, list[ImportProblem]]:
    tables: Tables = {}
    problems: list[ImportProblem] = []
    for key in SHEETS:
        f = Path(path) / f"{key}.csv"
        if not f.exists():
            continue
        if f.stat().st_size > MAX_FILE_BYTES:
            problems.append(ImportProblem("error", "FILE_TOO_LARGE", f"{f.name} is larger than {MAX_FILE_BYTES} bytes"))
            continue
        with f.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None) or []
            cols = [_norm_header(h) for h in header]
            out: list[tuple[int, Row]] = []
            for n, values in enumerate(reader, start=2):
                if n - 1 > MAX_ROWS:
                    problems.append(ImportProblem("error", "TOO_MANY_ROWS", f"more than {MAX_ROWS} rows", key))
                    break
                if not any(v.strip() for v in values):
                    continue
                out.append((n, {c: v for c, v in zip(cols, values, strict=False) if c}))
            tables[key] = out
    return tables, problems


def read_master(path: str | Path) -> MasterImport:
    """Read and check a workbook (``.xlsx``) or a CSV folder."""
    p = Path(path)
    tables, problems = read_csv_dir(p) if p.is_dir() else read_workbook(p)
    res = build_master(tables, source=p.name)
    res.problems[:0] = problems
    if problems and any(x.level == "error" for x in problems):
        res.master = None
    return res


# ---------------------------------------------------------------------------
# Building and checking
# ---------------------------------------------------------------------------


def _text(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s or None


class _Ctx:
    def __init__(self) -> None:
        self.problems: list[ImportProblem] = []

    def err(self, code: str, msg: str, sheet: str | None = None, row: int | None = None, col: str | None = None):
        self.problems.append(ImportProblem("error", code, msg, sheet, row, col))

    def warn(self, code: str, msg: str, sheet: str | None = None, row: int | None = None, col: str | None = None):
        self.problems.append(ImportProblem("warning", code, msg, sheet, row, col))


def _factor(v: Any, ctx: _Ctx, sheet: str, row: int) -> Decimal | None:
    if isinstance(v, bool):
        v = None
    if isinstance(v, float):
        if not v.is_integer():
            ctx.err("BAD_VALUE", f"factor {v!r} is a binary floating-point number; type it as text (e.g. '12.5')",
                    sheet, row, "factor")
            return None
        v = int(v)
    s = _text(v)
    if s is None:
        ctx.err("REQUIRED_VALUE_MISSING", "factor is empty", sheet, row, "factor")
        return None
    try:
        d = Decimal(s)
    except InvalidOperation:
        ctx.err("BAD_VALUE", f"factor {s!r} is not a number (use '.' as decimal separator, no thousands separator)",
                sheet, row, "factor")
        return None
    if not d.is_finite() or d <= 0:
        ctx.err("BAD_VALUE", f"factor {s!r} must be a positive number", sheet, row, "factor")
        return None
    return d


def _date(v: Any, ctx: _Ctx, sheet: str, row: int, col: str) -> date | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v).strip())
    except ValueError:
        ctx.err("BAD_VALUE", f"{col} {v!r} is not a date (YYYY-MM-DD)", sheet, row, col)
        return None


def _int(v: Any, ctx: _Ctx, sheet: str, row: int, col: str, default: int) -> int | None:
    s = _text(v)
    if s is None:
        return default
    if not s.isdigit() or int(s) < 1:
        ctx.err("BAD_VALUE", f"{col} {s!r} must be a whole number ≥ 1", sheet, row, col)
        return None
    return int(s)


def build_master(tables: Tables, source: str = "") -> MasterImport:
    ctx = _Ctx()
    for sheet, (required, _opt) in SHEETS.items():
        if sheet not in tables:
            ctx.err("MISSING_SHEET", f"sheet/file '{sheet}' is missing", sheet)
            continue
        present = set().union(*(r.keys() for _, r in tables[sheet])) if tables[sheet] else set()
        for col in required:
            if tables[sheet] and col not in present:
                ctx.err("MISSING_COLUMN", f"column '{col}' is missing", sheet, None, col)
    if ctx.problems:
        return MasterImport(source, None, ctx.problems)

    def need(sheet: str, n: int, r: Row, col: str) -> str | None:
        v = _text(r.get(col))
        if v is None:
            ctx.err("REQUIRED_VALUE_MISSING", f"'{col}' is empty", sheet, n, col)
        return v

    # UOMs
    uoms: dict[str, UomDef] = {}
    bases: dict[str, list[str]] = defaultdict(list)
    for n, r in tables["uoms"]:
        code, cat = need("uoms", n, r, "code"), need("uoms", n, r, "category")
        if code is None or cat is None:
            continue
        if not UOM_RE.match(code):
            ctx.err("BAD_VALUE", f"UOM code {code!r} must be A-Z, 0-9 or _ (max 20)", "uoms", n, "code")
            continue
        cat = cat.lower()
        if cat not in CATEGORIES:
            ctx.err("BAD_VALUE", f"category {cat!r} must be one of {', '.join(CATEGORIES)}", "uoms", n, "category")
            continue
        if code in uoms:
            ctx.err("DUPLICATE_KEY", f"UOM {code} is listed twice", "uoms", n, "code")
            continue
        uoms[code] = UomDef(code=code, category=cat, description=_text(r.get("description")) or "")  # type: ignore[arg-type]
        if (_text(r.get("base")) or "").upper() in ("Y", "YES", "TRUE", "1"):
            bases[cat].append(code)
    base_by_cat: dict[str, str] = {}
    for cat in sorted({u.category for u in uoms.values()}):
        marked = bases.get(cat, [])
        if len(marked) > 1:
            ctx.err("BASE_UOM", f"several base UOMs for {cat}: {', '.join(marked)}", "uoms")
        elif marked:
            base_by_cat[cat] = marked[0]
        elif cat == "count" and "PCS" in uoms:
            base_by_cat[cat] = "PCS"
        else:
            ctx.err("BASE_UOM", f"no base UOM marked for category {cat}", "uoms")

    # Products
    products: dict[str, Product] = {}
    for n, r in tables["products"]:
        code = need("products", n, r, "product_code")
        if code is None:
            continue
        if code in products:
            ctx.err("DUPLICATE_KEY", f"product {code} is listed twice", "products", n, "product_code")
            continue
        products[code] = Product(code=code, type=_text(r.get("product_type")),
                                 description=_text(r.get("description")) or "")

    # Variants
    variants: dict[str, Variant] = {}
    for n, r in tables["variants"]:
        sku, prod = need("variants", n, r, "sku_key"), need("variants", n, r, "product_code")
        if sku is None or prod is None:
            continue
        if sku in variants:
            ctx.err("DUPLICATE_KEY", f"SKU {sku} is listed twice", "variants", n, "sku_key")
            continue
        if prod not in products:
            ctx.err("UNKNOWN_PRODUCT", f"product {prod} is not in Products", "variants", n, "product_code")
            continue
        sellable = [s.strip() for s in (_text(r.get("sellable_uoms")) or "").split(",") if s.strip()]
        bad = [s for s in sellable if s not in uoms]
        if bad:
            ctx.err("UNKNOWN_UOM", f"sellable UOM(s) {', '.join(bad)} not in UOMs", "variants", n, "sellable_uoms")
            continue
        variants[sku] = Variant(product_code=prod, colour=_text(r.get("colour")), size=_text(r.get("size")),
                                sku_key=sku, sellable_uoms=sellable)
    used = {v.product_code for v in variants.values()}
    for code in products:
        if code not in used:
            ctx.warn("UNUSED_PRODUCT", f"product {code} has no variants", "products")

    # Pack levels
    levels: list[tuple[int, PackLevel]] = []
    seen: set[tuple] = set()
    for n, r in tables["pack_levels"]:
        item = need("pack_levels", n, r, "item")
        fu, tu = need("pack_levels", n, r, "from_uom"), need("pack_levels", n, r, "to_uom")
        factor = _factor(r.get("factor"), ctx, "pack_levels", n)
        ver = _int(r.get("level_version"), ctx, "pack_levels", n, "level_version", 1)
        ef = _date(r.get("effective_from"), ctx, "pack_levels", n, "effective_from")
        et = _date(r.get("effective_to"), ctx, "pack_levels", n, "effective_to")
        if None in (item, fu, tu, factor, ver):
            continue
        assert item and fu and tu and factor and ver
        if item not in products and item not in variants:
            ctx.err("UNKNOWN_PRODUCT", f"item {item} is neither a product code nor a SKU key", "pack_levels", n,
                    "item")
            continue
        missing = [u for u in (fu, tu) if u not in uoms]
        if missing:
            ctx.err("UNKNOWN_UOM", f"UOM(s) {', '.join(missing)} not in UOMs", "pack_levels", n)
            continue
        if fu == tu:
            ctx.err("BAD_VALUE", f"from_uom and to_uom are both {fu}", "pack_levels", n)
            continue
        if ef and et and et <= ef:
            ctx.err("BAD_VALUE", "effective_to must be after effective_from", "pack_levels", n, "effective_to")
            continue
        key = (item, fu, tu, ver, ef, et)
        if key in seen:
            ctx.err("DUPLICATE_KEY", f"pack level {item} {fu}->{tu} v{ver} is listed twice", "pack_levels", n)
            continue
        seen.add(key)
        if uoms[fu].category != uoms[tu].category:
            ctx.warn("CROSS_CATEGORY_LEVEL", f"{item}: {fu} ({uoms[fu].category}) -> {tu} ({uoms[tu].category}) "
                     "links two categories", "pack_levels", n)
        levels.append((n, PackLevel(item=item, from_uom=fu, to_uom=tu, factor=factor, version=ver,
                                    effective_from=ef, effective_to=et)))

    _check_consistency(levels, products, variants, ctx)

    counts = {"uoms": len(uoms), "products": len(products), "variants": len(variants), "pack_levels": len(levels)}
    if any(p.level == "error" for p in ctx.problems):
        return MasterImport(source, None, ctx.problems, counts)
    reg = UomRegistry(uoms=uoms, base_uom_by_category=base_by_cat)  # type: ignore[arg-type]
    master = MasterData(registry=reg, products=products, variants=variants, pack_levels=[lv for _, lv in levels])
    return MasterImport(source, master, ctx.problems, counts)


def _check_consistency(levels: list[tuple[int, PackLevel]], products: dict[str, Product],
                       variants: dict[str, Variant], ctx: _Ctx) -> None:
    """For every item (product, and each SKU = its product's levels overridden by its own) and every date on
    which the active set changes, the conversion graph must not contain two paths with different factors."""
    by_item: dict[str, list[tuple[int, PackLevel]]] = defaultdict(list)
    for n, lv in levels:
        by_item[lv.item].append((n, lv))
    targets: list[tuple[str, list[str]]] = [(p, [p]) for p in products if p in by_item]
    for sku, v in variants.items():
        if sku in by_item:
            targets.append((sku, [v.product_code, sku]))
    reported: set[tuple[str, frozenset]] = set()
    for label, keys in targets:
        rows = [x for k in keys for x in by_item.get(k, [])]
        dates: list[date | None] = [None, *sorted({lv.effective_from for _, lv in rows if lv.effective_from})]
        for d in dates:
            chosen: dict[frozenset, tuple[int, PackLevel]] = {}
            for k in keys:  # later keys (the SKU) override earlier ones (the product), as in the Converter
                best: dict[frozenset, tuple[int, PackLevel]] = {}
                for n, lv in by_item.get(k, []):
                    if d is not None and not lv.active_on(d):
                        continue
                    if d is None and lv.effective_from is not None:
                        continue
                    pair = frozenset((lv.from_uom, lv.to_uom))
                    if pair not in best or lv.version > best[pair][1].version:
                        best[pair] = (n, lv)
                chosen.update(best)
            bad = _cycle_conflict([lv for _, lv in chosen.values()])
            if bad:
                rows_involved = sorted(n for n, lv in chosen.values() if frozenset((lv.from_uom, lv.to_uom)) in bad[1])
                sig = (label, frozenset(rows_involved))
                if sig not in reported:
                    reported.add(sig)
                    when = f" (from {d})" if d else ""
                    ctx.err("INCONSISTENT_CONVERSION", f"{label}{when}: {bad[0]}; rows {rows_involved}", "pack_levels")


def _cycle_conflict(levels: list[PackLevel]) -> tuple[str, set[frozenset]] | None:
    """Assign each UOM a value in units of a root; an edge that disagrees with values already assigned is a conflict.
    Returns a message and the UOM pairs involved."""
    adj: dict[str, list[tuple[str, Fraction, PackLevel]]] = defaultdict(list)
    for lv in levels:
        f = Fraction(lv.factor)
        adj[lv.from_uom].append((lv.to_uom, f, lv))
        adj[lv.to_uom].append((lv.from_uom, 1 / f, lv))
    value: dict[str, Fraction] = {}
    for root in adj:
        if root in value:
            continue
        value[root] = Fraction(1)
        stack = [root]
        while stack:
            u = stack.pop()
            for w, f, lv in adj[u]:
                # 1 u = f w  →  value[u] = f * value[w]  →  value[w] = value[u] / f
                expect = value[u] / f
                if w not in value:
                    value[w] = expect
                    stack.append(w)
                elif value[w] != expect:
                    return (f"1 {u} = {lv.factor} {w} by one path but {value[u] / value[w]} {w} by another",
                            {frozenset((x.from_uom, x.to_uom)) for x in levels})
    return None


def override_conflicts(master: MasterData, customer_code: str) -> list[str]:
    """Approved-or-proposed customer overrides (§12.3) replace the standard factor for their UOM pair. Check that,
    for every overridden item, the combined conversion graph still has one factor per path."""
    out: list[str] = []
    ovr = [o for o in master.overrides if o.customer_code == customer_code]
    for item in sorted({o.item for o in ovr}):
        v = master.variants.get(item)
        keys = [v.product_code, item] if v else [item]
        chosen: dict[frozenset, PackLevel] = {}
        for k in keys:
            for lv in master.pack_levels:
                if lv.item == k and lv.effective_from is None:
                    chosen[frozenset((lv.from_uom, lv.to_uom))] = lv
        for k in keys:
            for o in ovr:
                if o.item == k and o.effective_from is None:
                    chosen[frozenset((o.from_uom, o.to_uom))] = o
        bad = _cycle_conflict(list(chosen.values()))
        if bad:
            out.append(f"{item}: {bad[0]}")
    return out
