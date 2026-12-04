"""Output policies (§12.7) and rounding policies (§12.8): what quantity/UOM a destination receives."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from po_core import issue_codes as ic
from po_core.normalize.outcome import Outcome, problem
from po_core.uom.convert import Converter, frac_str, fraction_to_decimal


class Rounding(StrEnum):
    REJECT = "reject"  # default: flag, produce no value
    UP = "roundUp"
    DOWN = "roundDown"
    FRACTIONAL = "allowFractional"
    SPLIT = "splitMixed"


class OutputPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["asOrdered", "fixed", "base", "largestWhole"]
    uom: str | None = None  # for kind=fixed
    allow_mixed: bool = False  # for kind=largestWhole
    rounding: Rounding = Rounding.REJECT

    @model_validator(mode="after")
    def _fixed_needs_uom(self) -> OutputPolicy:
        if self.kind == "fixed" and not self.uom:
            raise ValueError("fixed output policy requires 'uom'")
        return self


@dataclass(frozen=True)
class QtyPart:
    quantity: Decimal
    uom: str

    def __str__(self) -> str:
        return f"{self.quantity} {self.uom}"


def _units_desc(conv: Converter, item_keys: Sequence[str], ordered_uom: str) -> list[tuple[str, Fraction]]:
    """Same-category units reachable from ordered_uom, with size expressed in ordered_uom, largest first."""
    cat = conv.registry.category(ordered_uom)
    out: list[tuple[str, Fraction]] = []
    for u in conv.units(item_keys, ordered_uom):
        if conv.registry.category(u) != cat:
            continue
        f = conv.factor(u, ordered_uom, item_keys)
        if f.value is not None:
            out.append((u, f.value.factor))
    return sorted(out, key=lambda t: t[1], reverse=True)


def _greedy(qty_ordered: Fraction, units: list[tuple[str, Fraction]]) -> tuple[list[tuple[Fraction, str]], Fraction]:
    parts, remaining = [], qty_ordered
    for u, size in units:
        n = math.floor(remaining / size)
        if n > 0:
            parts.append((Fraction(n), u))
            remaining -= n * size
    return parts, remaining


def _dec(f: Fraction) -> Decimal:
    d = fraction_to_decimal(f)
    assert d is not None
    return d


def apply_output_policy(
    qty: Decimal,
    ordered_uom: str,
    item_keys: Sequence[str],
    policy: OutputPolicy,
    conv: Converter,
) -> Outcome[list[QtyPart]]:
    q = Fraction(qty)

    if policy.kind == "asOrdered":
        return Outcome([QtyPart(qty, ordered_uom)], rule="output:asOrdered")

    if policy.kind == "largestWhole":
        units = _units_desc(conv, item_keys, ordered_uom)
        if q == 0:
            return Outcome([QtyPart(Decimal(0), units[0][0] if units else ordered_uom)], rule="output:largestWhole")
        if policy.allow_mixed:
            parts, rem = _greedy(q, units)
            if rem == 0:
                return Outcome([QtyPart(_dec(n), u) for n, u in parts], rule="output:largestWhole(mixed)")
            return Outcome(None, problems=(problem(ic.NON_WHOLE_CONVERSION,
                                                   f"{qty} {ordered_uom} cannot be split into whole packs",
                                                   remainder=frac_str(rem)),))
        for u, size in units:
            v = q / size
            if v.denominator == 1:
                return Outcome([QtyPart(_dec(v), u)], rule=f"output:largestWhole->{u}")
        return Outcome(None, problems=(problem(ic.NON_WHOLE_CONVERSION,
                                               f"{qty} {ordered_uom} is not a whole number of any pack level"),))

    target = policy.uom if policy.kind == "fixed" else conv.registry.base_for(ordered_uom)
    if target is None:
        return Outcome(None, problems=(problem(ic.UOM_NOT_IN_REGISTRY, f"no base UOM for {ordered_uom}"),))
    res = conv.convert(qty, ordered_uom, target, item_keys)
    if res.value is None:
        return Outcome(None, problems=res.problems)
    v = res.value.value
    rule = f"output:{policy.kind}->{target}"
    if v.denominator == 1:
        return Outcome([QtyPart(_dec(v), target)], rule=rule)

    # Non-whole result: apply rounding policy.
    match policy.rounding:
        case Rounding.REJECT:
            return Outcome(None, problems=(problem(ic.NON_WHOLE_CONVERSION,
                                                   f"{qty} {ordered_uom} = {frac_str(v)} {target} (not whole)",
                                                   exact=frac_str(v), target=target),))
        case Rounding.UP:
            return Outcome([QtyPart(Decimal(math.ceil(v)), target)], rule=rule + ":roundUp")
        case Rounding.DOWN:
            return Outcome([QtyPart(Decimal(math.floor(v)), target)], rule=rule + ":roundDown")
        case Rounding.FRACTIONAL:
            d = fraction_to_decimal(v)
            if d is None:
                return Outcome(None, problems=(problem(ic.NON_TERMINATING_DECIMAL,
                                                       f"{frac_str(v)} {target} has no exact decimal form",
                                                       exact=frac_str(v)),))
            return Outcome([QtyPart(d, target)], rule=rule + ":fractional")
        case Rounding.SPLIT:
            target_size = conv.factor(target, ordered_uom, item_keys).value
            assert target_size is not None
            units = [(u, s) for u, s in _units_desc(conv, item_keys, ordered_uom) if s <= target_size.factor]
            parts, rem = _greedy(q, units)
            if rem != 0:
                return Outcome(None, problems=(problem(ic.NON_WHOLE_CONVERSION,
                                                       f"{qty} {ordered_uom} cannot be split into whole packs",
                                                       remainder=frac_str(rem)),))
            return Outcome([QtyPart(_dec(n), u) for n, u in parts], rule=rule + ":splitMixed")
    raise AssertionError(policy.rounding)
