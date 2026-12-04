"""Number parsing (§11.3): profile-configured separators, exact Decimal, never guess."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from po_core import issue_codes as ic
from po_core.normalize.outcome import Outcome, problem


@dataclass(frozen=True)
class NumberFormat:
    decimal_separator: str | None = None
    thousands_separator: str | None = None
    strip_symbols: tuple[str, ...] = ()
    strip_insignificant: bool = False

    @property
    def rule(self) -> str:
        return f"number(decimal={self.decimal_separator!r},thousands={self.thousands_separator!r})"


_SEPARATOR_CHARS = ".,' "


def parse_number(raw: str | None, fmt: NumberFormat) -> Outcome[Decimal]:
    if raw is None or raw.strip() == "":
        return Outcome(None)

    s = raw.strip()
    for sym in fmt.strip_symbols:
        s = s.replace(sym, "")
    s = s.strip()

    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1].strip()
    elif s.startswith("-"):
        negative, s = True, s[1:].strip()

    if fmt.decimal_separator is None and fmt.thousands_separator is None:
        if re.fullmatch(r"\d+", s):
            return Outcome(_finish(Decimal(s), negative, fmt), rule=fmt.rule)
        if re.fullmatch(r"[\d.,' ]+", s) and any(c in s for c in _SEPARATOR_CHARS):
            return Outcome(
                None,
                problems=(
                    problem(ic.NUMBER_AMBIGUOUS, f"'{raw}' contains separators but no convention is configured",
                            raw=raw),
                ),
            )
        return Outcome(None, problems=(problem(ic.NUMBER_PARSE_ERROR, f"'{raw}' is not a number", raw=raw),))

    t = re.escape(fmt.thousands_separator) if fmt.thousands_separator else None
    d = re.escape(fmt.decimal_separator) if fmt.decimal_separator else None
    int_part = rf"(?:\d{{1,3}}(?:{t}\d{{3}})+|\d+)" if t else r"\d+"
    frac_part = rf"(?:{d}\d+)?" if d else ""
    if not re.fullmatch(int_part + frac_part, s):
        return Outcome(
            None,
            problems=(
                problem(ic.NUMBER_PARSE_ERROR, f"'{raw}' does not match {fmt.rule}", raw=raw),
            ),
        )

    canonical = s
    if fmt.thousands_separator:
        canonical = canonical.replace(fmt.thousands_separator, "")
    if fmt.decimal_separator and fmt.decimal_separator != ".":
        canonical = canonical.replace(fmt.decimal_separator, ".")
    return Outcome(_finish(Decimal(canonical), negative, fmt), rule=fmt.rule)


def _finish(v: Decimal, negative: bool, fmt: NumberFormat) -> Decimal:
    if negative:
        v = -v
    if fmt.strip_insignificant:
        v = v.quantize(Decimal(1)) if v == v.to_integral_value() else v.normalize()
    return v
