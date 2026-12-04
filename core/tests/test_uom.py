from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest
from conftest import make_master

from po_core import issue_codes as ic
from po_core.uom import Converter, OutputPolicy, PackLevel, Rounding, apply_output_policy

ITEM = ["2038", "2038-BLUE-XS"]


def conv(**kw) -> Converter:
    return Converter(make_master(**kw), customer_code="GLOBEX")


def parts(out) -> list[str]:
    assert out.value is not None, out.problems
    return [str(p) for p in out.value]


# --- conversion engine (§12.8) -------------------------------------------------------------------

def test_base_conversion_three_layers():
    # §12.5: as written "1,000 /100P" -> as ordered 1000 BOX100 -> base 100000 PCS
    out = conv().to_base(Decimal(1000), "BOX100", ITEM)
    assert out.value.value == Fraction(100000)
    assert out.value.trace.to_uom == "PCS"
    assert [(s.from_uom, s.to_uom, s.factor) for s in out.value.trace.steps] == [("BOX100", "PCS", "100")]


def test_customer_override_takes_precedence():
    with_ovr = conv().convert(Decimal(1000), "BOX100", "CTN", ITEM)
    assert with_ovr.value.value == 50
    assert with_ovr.value.trace.steps[0].source.startswith("override:GLOBEX")
    standard = Converter(make_master(), customer_code="OTHER").convert(Decimal(1000), "BOX100", "CTN", ITEM)
    assert standard.value.value == 100


def test_unapproved_override_ignored():
    out = conv(override_approved=False).convert(Decimal(1000), "BOX100", "CTN", ITEM)
    assert out.value.value == 100


def test_multi_step_path():
    out = conv().convert(Decimal(2), "PALLET", "PCS", ITEM)  # 2 × 40 CTN × 20 BOX100 × 100 PCS
    assert out.value.value == 160000
    assert len(out.value.trace.steps) == 3


def test_no_path_never_guesses():
    out = conv().convert(Decimal(1), "BOX100", "KG", ITEM)
    assert out.value is None and out.problems[0].code == ic.NO_CONVERSION_PATH


def test_unregistered_uom():
    out = conv().convert(Decimal(1), "/100P", "PCS", ITEM)
    assert out.problems[0].code == ic.UOM_NOT_IN_REGISTRY


def test_case_not_assumed_equal_to_carton():
    assert conv().convert(Decimal(1), "CASE", "CTN", ITEM).problems[0].code == ic.NO_CONVERSION_PATH


def test_inconsistent_master_data_detected():
    direct = PackLevel(item="2038", from_uom="CTN", to_uom="PCS", factor=Decimal(1000))  # agrees with 10/ctn only
    out = conv(extra_levels=[direct]).convert(Decimal(1), "CTN", "PCS", ITEM)
    assert out.value is None and out.problems[0].code == ic.CONVERSION_INCONSISTENT


def test_effective_dated_versions():
    v2 = PackLevel(item="2038", from_uom="CTN", to_uom="BOX100", factor=Decimal(12), version=2,
                   effective_from=date(2027, 1, 1))
    m = make_master(with_override=False, extra_levels=[v2])
    assert Converter(m, as_of=date(2026, 12, 1)).factor("CTN", "BOX100", ITEM).value.factor == 10
    assert Converter(m, as_of=date(2027, 1, 1)).factor("CTN", "BOX100", ITEM).value.factor == 12


def test_exact_arithmetic_no_float_drift():
    m = make_master(with_override=False,
                    extra_levels=[PackLevel(item="X", from_uom="CTN", to_uom="BOX100", factor=Decimal(3))])
    out = Converter(m).convert(Decimal(1), "BOX100", "CTN", ["X"])
    assert out.value.value == Fraction(1, 3)


# --- output policies (§12.7) — Globex XS row: 1000 BOX100 ------------------------------------

@pytest.mark.parametrize(("policy", "expected"), [
    (OutputPolicy(kind="asOrdered"), ["1000 BOX100"]),
    (OutputPolicy(kind="fixed", uom="CTN"), ["50 CTN"]),
    (OutputPolicy(kind="base"), ["100000 PCS"]),
    (OutputPolicy(kind="largestWhole"), ["50 CTN"]),  # 1.25 PALLET is not whole
])
def test_output_policies_globex_xs(policy, expected):
    assert parts(apply_output_policy(Decimal(1000), "BOX100", ITEM, policy, conv())) == expected


def test_largest_whole_mixed():
    out = apply_output_policy(Decimal(1003), "BOX100", ITEM, OutputPolicy(kind="largestWhole", allow_mixed=True),
                              conv())
    assert parts(out) == ["1 PALLET", "10 CTN", "3 BOX100"]


# --- rounding policies (§12.8): 1010 BOX100 -> 50.5 CTN ------------------------------------------

@pytest.mark.parametrize(("rounding", "expected"), [
    (Rounding.UP, ["51 CTN"]),
    (Rounding.DOWN, ["50 CTN"]),
    (Rounding.FRACTIONAL, ["50.5 CTN"]),
    (Rounding.SPLIT, ["50 CTN", "10 BOX100"]),
])
def test_rounding_policies(rounding, expected):
    out = apply_output_policy(Decimal(1010), "BOX100", ITEM, OutputPolicy(kind="fixed", uom="CTN",
                                                                         rounding=rounding), conv())
    assert parts(out) == expected


def test_reject_is_default_and_flags():
    out = apply_output_policy(Decimal(1010), "BOX100", ITEM, OutputPolicy(kind="fixed", uom="CTN"), conv())
    assert out.value is None and out.problems[0].code == ic.NON_WHOLE_CONVERSION


def test_fractional_non_terminating_flagged():
    m = make_master(with_override=False,
                    extra_levels=[PackLevel(item="X", from_uom="CTN", to_uom="BOX100", factor=Decimal(3))])
    out = apply_output_policy(Decimal(1), "BOX100", ["X"],
                              OutputPolicy(kind="fixed", uom="CTN", rounding=Rounding.FRACTIONAL), Converter(m))
    assert out.problems[0].code == ic.NON_TERMINATING_DECIMAL


def test_fixed_policy_requires_uom():
    with pytest.raises(ValueError):
        OutputPolicy(kind="fixed")
