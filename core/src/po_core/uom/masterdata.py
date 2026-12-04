"""Product master data (§14) and UOM registry (§12.1). Maintained by administrators, never by the LLM."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

UomCode = Annotated[str, Field(pattern=r"^[A-Z0-9_]{1,20}$")]
Category = Literal["count", "weight", "length", "volume"]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UomDef(_M):
    code: UomCode
    category: Category
    description: str = ""


class UomRegistry(_M):
    uoms: dict[str, UomDef]
    base_uom_by_category: dict[Category, UomCode] = Field(default_factory=lambda: {"count": "PCS"})  # §27 #4

    @model_validator(mode="after")
    def _consistent(self) -> UomRegistry:
        for k, u in self.uoms.items():
            if k != u.code:
                raise ValueError(f"registry key {k!r} != code {u.code!r}")
        for cat, base in self.base_uom_by_category.items():
            if base not in self.uoms or self.uoms[base].category != cat:
                raise ValueError(f"base UOM {base!r} for {cat} is not a registered {cat} UOM")
        return self

    def category(self, code: str) -> str | None:
        u = self.uoms.get(code)
        return None if u is None else u.category

    def base_for(self, code: str) -> str | None:
        cat = self.category(code)
        return None if cat is None else self.base_uom_by_category.get(cat)  # type: ignore[arg-type]


class _Effective(_M):
    version: int = Field(default=1, ge=1)
    effective_from: date | None = None
    effective_to: date | None = None  # exclusive

    def active_on(self, as_of: date | None) -> bool:
        if as_of is None:
            return True
        if self.effective_from and as_of < self.effective_from:
            return False
        return not (self.effective_to and as_of >= self.effective_to)


class PackLevel(_Effective):
    """1 ``from_uom`` = ``factor`` ``to_uom`` for ``item`` (a product code or a SKU key)."""

    item: str
    from_uom: UomCode
    to_uom: UomCode
    factor: Decimal = Field(gt=0)


class CustomerPackOverride(PackLevel):
    """§12.3: customer + item specific factor, takes precedence for that customer only."""

    customer_code: str
    approved: bool = False


class Product(_M):
    code: str
    type: str | None = None
    description: str = ""


class Variant(_M):
    product_code: str
    colour: str | None = None
    size: str | None = None
    sku_key: str
    sellable_uoms: list[UomCode] = Field(default_factory=list)


class MasterData(_M):
    version: str = "unversioned"
    registry: UomRegistry
    products: dict[str, Product] = Field(default_factory=dict)
    variants: dict[str, Variant] = Field(default_factory=dict)  # by sku_key
    pack_levels: list[PackLevel] = Field(default_factory=list)
    overrides: list[CustomerPackOverride] = Field(default_factory=list)

    @model_validator(mode="after")
    def _uoms_registered(self) -> MasterData:
        for lvl in [*self.pack_levels, *self.overrides]:
            for code in (lvl.from_uom, lvl.to_uom):
                if code not in self.registry.uoms:
                    raise ValueError(f"pack level for {lvl.item} uses unregistered UOM {code!r}")
        for v in self.variants.values():
            for code in v.sellable_uoms:
                if code not in self.registry.uoms:
                    raise ValueError(f"variant {v.sku_key} sellable UOM {code!r} is not registered")
        return self
