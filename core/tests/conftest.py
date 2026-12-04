"""Shared fixtures. Everything here is synthetic, built from Blueprint Appendix A, not real documents.

Master data figures for item 2038 are the *illustrative* ones from §12.2 (100 PCS/BOX100,
10 BOX100/CTN, 40 CTN/PALLET) plus a Globex override of 20 BOX100/CTN (§12.3).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from po_core.models import RawCell, RawLine, RawOrder
from po_core.profiles import load_profile
from po_core.profiles.model import Profile
from po_core.uom import CustomerPackOverride, MasterData, PackLevel, UomDef, UomRegistry, Variant

REPO = Path(__file__).resolve().parents[2]
GLOBEX_PROFILE = REPO / "profiles" / "GLOBEX" / "v1.json"


@pytest.fixture
def globex_profile() -> Profile:
    return load_profile(GLOBEX_PROFILE)


def make_registry() -> UomRegistry:
    defs = [
        ("PCS", "count", "Piece"),
        ("BOX100", "count", "Box of 100 pieces"),
        ("BOX200", "count", "Box of 200 pieces"),
        ("CTN", "count", "Carton"),
        ("CASE", "count", "Case (not assumed equal to carton)"),
        ("PALLET", "count", "Pallet"),
        ("KG", "weight", "Kilogram"),
    ]
    return UomRegistry(
        uoms={c: UomDef(code=c, category=cat, description=d) for c, cat, d in defs},  # type: ignore[arg-type]
        base_uom_by_category={"count": "PCS", "weight": "KG"},
    )


def make_master(*, with_override: bool = True, extra_levels: list[PackLevel] | None = None,
                override_approved: bool = True) -> MasterData:
    levels = [
        PackLevel(item="2038", from_uom="BOX100", to_uom="PCS", factor=Decimal(100)),
        PackLevel(item="2038", from_uom="CTN", to_uom="BOX100", factor=Decimal(10)),
        PackLevel(item="2038", from_uom="PALLET", to_uom="CTN", factor=Decimal(40)),
        *(extra_levels or []),
    ]
    overrides = []
    if with_override:
        overrides.append(CustomerPackOverride(customer_code="GLOBEX", item="2038", from_uom="CTN",
                                              to_uom="BOX100", factor=Decimal(20), approved=override_approved))
    variants = {
        f"2038-BLUE-{s}": Variant(product_code="2038", colour="BLUE", size=s, sku_key=f"2038-BLUE-{s}",
                                  sellable_uoms=["BOX100", "CTN"])
        for s in ["XS", "S", "M", "L", "XL"]
    }
    return MasterData(version="test-1", registry=make_registry(), variants=variants, pack_levels=levels,
                      overrides=overrides)


# ItemNo, description fragment, color, size, Q'TY/ctn, Q'TY, UNIT, PRICE, AMOUNT, ctn Q'TY
GLOBEX_ROWS = [
    ("#2038", "Nitrile Gloves LONG", "blue", "XS", "20", "1,000", "/100P", "$0.000", "$0.00", "50"),
    ("#2038", "(Powder Free-Finger Textured)", "blue", "S", "20", "1,600", "/100P", "$0.000", "$0.00", "80"),
    ("#2038", "(AQL1.5) (M6.2±0.2g)", "blue", "M", "20", "5,200", "/100P", "$0.000", "$0.00", "260"),
    ("#2038", "(M6.2±0.3g)", "blue", "L", "20", "2,400", "/101P", "$0.000", "$0.00", "120"),
    ("#2038", "※CHLORINATED", "blue", "LL", "20", "0", "/100P", "$0.000", "$0.00", "0"),
]
_FIELDS = ["productCode", "descriptionFragment", "colour", "size", "printedPackQty", "quantity", "uom",
           "unitPrice", "amount", "printedPackageCount"]


def globex_raw(*, wrong_column: bool = False) -> RawOrder:
    """The PO as written. ``wrong_column`` reproduces the earlier failure: carton count read as quantity."""
    lines = []
    for i, row in enumerate(GLOBEX_ROWS, start=1):
        cells = {f: RawCell(raw=v) for f, v in zip(_FIELDS, row, strict=True)}
        if wrong_column:
            cells["quantity"] = RawCell(raw=row[9])
        lines.append(RawLine(source_row=i, product_group_id="G1", cells=cells))
    header = {
        "poNumber": "GX00000001",
        "poDate": "16-Apr-26",
        "delivery": "Shortest Delivery Time",
        "destination": "NAGOYA JAPAN",
        "paymentTerms": "100% TT against copy of shipping docs.",
        "specialInstructions": "Special Layering Method to remove from cuff",
        "incoterm": "FOB",
        "printedTotalQuantity": "10,200",
        "printedTotalPackages": "510",
        "printedTotalAmount": "$0.00",
    }
    # Delivery type comes from the "ETD" value prefix on the SHIPMENT line (finding F2).
    return RawOrder(header={k: RawCell(raw=v) for k, v in header.items()}, lines=lines, delivery_type="ETD")
