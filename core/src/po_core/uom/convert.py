"""UOM conversion engine (§12.8): exact rational arithmetic, override-first path finding, full trace.

No path -> problem. Several paths with different results -> problem (inconsistent master data).
Never guesses.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

from po_core import issue_codes as ic
from po_core.models import ConversionStep, ConversionTrace
from po_core.normalize.outcome import Outcome, problem
from po_core.uom.masterdata import MasterData, PackLevel

_MAX_PATHS = 64


@dataclass(frozen=True)
class Edge:
    from_uom: str
    to_uom: str
    factor: Fraction  # 1 from_uom = factor to_uom
    source: str


@dataclass(frozen=True)
class Conversion:
    value: Fraction
    factor: Fraction
    trace: ConversionTrace


def frac_str(f: Fraction) -> str:
    return str(f.numerator) if f.denominator == 1 else f"{f.numerator}/{f.denominator}"


def fraction_to_decimal(f: Fraction) -> Decimal | None:
    """Exact Decimal for terminating fractions; None if the expansion does not terminate."""
    d = f.denominator
    for p in (2, 5):
        while d % p == 0:
            d //= p
    if d != 1:
        return None
    if f.denominator == 1:
        return Decimal(f.numerator)  # avoid normalize() turning 50 into 5E+1
    with localcontext() as ctx:
        ctx.prec = 60
        return (Decimal(f.numerator) / Decimal(f.denominator)).normalize()


class Converter:
    def __init__(self, master: MasterData, customer_code: str | None = None, as_of: date | None = None):
        self.master = master
        self.registry = master.registry
        self.customer_code = customer_code
        self.as_of = as_of

    # -- graph ---------------------------------------------------------------------------------

    def edges(self, item_keys: Sequence[str]) -> list[Edge]:
        """Precedence (later wins per unordered UOM pair): standard levels for each item key in
        order given (e.g. product code, then SKU key), then approved customer overrides likewise."""
        chosen: dict[frozenset[str], Edge] = {}

        def take(levels: list[PackLevel], label: str) -> None:
            for key in item_keys:
                best: dict[frozenset[str], PackLevel] = {}
                for lvl in levels:
                    if lvl.item != key or not lvl.active_on(self.as_of):
                        continue
                    pair = frozenset((lvl.from_uom, lvl.to_uom))
                    if pair not in best or lvl.version > best[pair].version:
                        best[pair] = lvl
                for pair, lvl in best.items():
                    src = f"{label}:{key}:v{lvl.version}"
                    chosen[pair] = Edge(lvl.from_uom, lvl.to_uom, Fraction(lvl.factor), src)

        take(self.master.pack_levels, "master")
        if self.customer_code:
            ovr = [o for o in self.master.overrides if o.approved and o.customer_code == self.customer_code]
            take(ovr, f"override:{self.customer_code}")  # type: ignore[arg-type]
        return list(chosen.values())

    def _adjacency(self, item_keys: Sequence[str]) -> dict[str, list[tuple[str, Fraction, Edge]]]:
        adj: dict[str, list[tuple[str, Fraction, Edge]]] = {}
        for e in self.edges(item_keys):
            adj.setdefault(e.from_uom, []).append((e.to_uom, e.factor, e))
            adj.setdefault(e.to_uom, []).append((e.from_uom, 1 / e.factor, e))
        return adj

    def units(self, item_keys: Sequence[str], related_to: str) -> list[str]:
        """UOMs reachable from ``related_to`` for these items (including itself)."""
        adj = self._adjacency(item_keys)
        seen, stack = {related_to}, [related_to]
        while stack:
            for nxt, _, _ in adj.get(stack.pop(), []):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return sorted(seen)

    # -- conversion ----------------------------------------------------------------------------

    def factor(self, from_uom: str, to_uom: str, item_keys: Sequence[str]) -> Outcome[Conversion]:
        """How many ``to_uom`` in one ``from_uom``."""
        for code in (from_uom, to_uom):
            if code not in self.registry.uoms:
                return Outcome(None, problems=(problem(ic.UOM_NOT_IN_REGISTRY, f"UOM {code!r} is not registered",
                                                       uom=code),))
        if from_uom == to_uom:
            trace = ConversionTrace(from_uom=from_uom, to_uom=to_uom, steps=[], result="1")
            return Outcome(Conversion(Fraction(1), Fraction(1), trace), rule="identity")

        adj = self._adjacency(item_keys)
        paths: list[tuple[Fraction, list[tuple[str, str, Fraction, Edge]]]] = []

        def dfs(node: str, acc: Fraction, visited: set[str], steps: list[tuple[str, str, Fraction, Edge]]) -> None:
            if len(paths) >= _MAX_PATHS:
                return
            if node == to_uom:
                paths.append((acc, list(steps)))
                return
            for nxt, f, e in adj.get(node, []):
                if nxt in visited:
                    continue
                visited.add(nxt)
                steps.append((node, nxt, f, e))
                dfs(nxt, acc * f, visited, steps)
                steps.pop()
                visited.discard(nxt)

        dfs(from_uom, Fraction(1), {from_uom}, [])
        if not paths:
            return Outcome(None, problems=(problem(ic.NO_CONVERSION_PATH,
                                                   f"no conversion from {from_uom} to {to_uom} for {list(item_keys)}",
                                                   fromUom=from_uom, toUom=to_uom, items=list(item_keys)),))
        distinct = {f for f, _ in paths}
        if len(distinct) > 1:
            return Outcome(None, problems=(problem(
                ic.CONVERSION_INCONSISTENT,
                f"master data gives different factors {from_uom}->{to_uom}: {sorted(frac_str(f) for f in distinct)}",
                fromUom=from_uom, toUom=to_uom, factors=sorted(frac_str(f) for f in distinct)),))
        factor, steps = min(paths, key=lambda p: len(p[1]))
        trace = ConversionTrace(
            from_uom=from_uom,
            to_uom=to_uom,
            steps=[ConversionStep(from_uom=a, to_uom=b, factor=frac_str(f), source=e.source) for a, b, f, e in steps],
            result=frac_str(factor),
        )
        return Outcome(Conversion(factor, factor, trace), rule="convert")

    def convert(self, qty: Decimal | Fraction, from_uom: str, to_uom: str,
                item_keys: Sequence[str]) -> Outcome[Conversion]:
        f = self.factor(from_uom, to_uom, item_keys)
        if f.value is None:
            return f
        value = Fraction(qty) * f.value.factor
        tr = f.value.trace.model_copy(update={"result": frac_str(value)})
        return Outcome(Conversion(value, f.value.factor, tr), rule=f.rule)

    def to_base(self, qty: Decimal | Fraction, from_uom: str, item_keys: Sequence[str]) -> Outcome[Conversion]:
        base = self.registry.base_for(from_uom)
        if base is None:
            return Outcome(None, problems=(problem(ic.UOM_NOT_IN_REGISTRY,
                                                   f"UOM {from_uom!r} is not registered or has no base UOM",
                                                   uom=from_uom),))
        return self.convert(qty, from_uom, base, item_keys)
