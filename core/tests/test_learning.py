"""Controlled learning (§17), teach by clicking (§16.4), version diff and regression comparison (§23.3).
Synthetic data only."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "fixtures"))
from synthetic_po import write_po

from po_core.learning import (
    Box,
    ConfirmedEdit,
    PageWord,
    Suggestion,
    apply_suggestions,
    compare,
    dictionary_suggestions,
    header_suggestion,
    json_diff,
    label_left_of,
    metrics,
)
from po_core.pipeline import process
from po_core.profiles.loader import validate_profile_data
from po_core.scoring import GroundTruth, score

FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "profiles" / "TESTCO" / "v1.json"


@pytest.fixture
def pj():
    return json.loads(FIX.read_text(encoding="utf-8"))


@pytest.fixture
def profile(pj):
    return validate_profile_data(pj)


def test_confirmed_dictionary_corrections_become_suggestions(profile):
    edits = [ConfirmedEdit("size", "XS ", "S"), ConfirmedEdit("size", "xs", "S"),  # same change twice
             ConfirmedEdit("size", "M", "M"),  # already mapped that way
             ConfirmedEdit("size", "L", "M"),  # changes an existing mapping
             ConfirmedEdit("size", None, "S"), ConfirmedEdit("quantity", "1,100", "1200")]
    got = dictionary_suggestions(edits, profile)
    assert [(s.target, s.key, s.value, s.replaces) for s in got] == [("size", "XS", "S", None), ("size", "L", "M", "L")]
    assert got[0].describe() == "size dictionary: 'XS' → 'S'"


def test_apply_creates_valid_profile_json_and_refuses_conflicts(pj):
    s1 = Suggestion(kind="dictionaryEntry", target="size", key="XS", value="S")
    s2 = Suggestion(kind="dictionaryEntry", target="colour", key="NVY", value="NAVY")
    s3 = Suggestion(kind="dictionaryEntry", target="size", key="l", value="XL")  # replaces key "L" (case-insensitive)
    new = apply_suggestions(pj, [s1, s2, s3])
    assert new["dictionaries"] == {"size": {"S": "S", "M": "M", "XS": "S", "l": "XL"}, "colour": {"NVY": "NAVY"}}
    assert pj["dictionaries"] == {"size": {"S": "S", "M": "M", "L": "L"}}  # input untouched
    validate_profile_data(new)
    with pytest.raises(ValueError, match="different values"):
        apply_suggestions(pj, [s1, Suggestion(kind="dictionaryEntry", target="size", key="xs", value="M")])


WORDS = [PageWord("PO", 40, 62, 52, 72), PageWord("NO.", 54, 62, 70, 72), PageWord("T-1001", 110, 62, 140, 72),
         PageWord("DATE", 40, 77, 64, 87), PageWord("2026-12-01", 110, 77, 160, 87),
         PageWord("Ship", 300, 62, 320, 72)]


def test_label_left_of_a_box():
    assert label_left_of(Box(1, 105, 60, 150, 74), WORDS) == "PO NO."
    assert label_left_of(Box(1, 295, 60, 330, 74), WORDS) is None  # nothing within reach on the left
    assert label_left_of(Box(1, 500, 60, 550, 74), WORDS) is None  # empty box


def test_teach_suggests_alias_or_region(pj, profile):
    # field read by label, new label found -> alias
    s = header_suggestion("poDate", Box(1, 105, 75, 170, 89), [*WORDS[:3], PageWord("Order:", 40, 77, 70, 87),
                                                               *WORDS[4:]], profile)
    assert (s.kind, s.key) == ("headerAlias", "Order")  # trailing colon dropped
    # label already known -> nothing new to learn from the label: region
    s = header_suggestion("poNumber", Box(1, 105, 60, 150, 74), WORDS, profile)
    assert s.kind == "headerRegion" and s.value == {"page": 1, "x0": 103.0, "top": 58.0, "x1": 152.0, "bottom": 76.0}
    new = apply_suggestions(pj, [s])
    assert new["header"]["poNumber"]["strategy"] == "region" and new["header"]["poNumber"]["aliases"] == ["PO NO."]
    validate_profile_data(new)
    # a field without a rule gets one with the right type
    s = header_suggestion("delivery", Box(1, 330, 60, 380, 74), [*WORDS, PageWord("17/12", 335, 62, 360, 72)],
                          profile)
    assert (s.kind, s.key) == ("headerAlias", "Ship")
    rule = apply_suggestions(pj, [s])["header"]["delivery"]
    assert rule == {"type": "dateOrTerm", "aliases": ["Ship"], "strategy": "labelRight"}
    with pytest.raises(ValueError):
        header_suggestion("notAField", Box(1, 0, 0, 1, 1), WORDS, profile)


def test_json_diff():
    a = {"a": 1, "b": {"c": [1, 2]}, "d/e": "x"}
    b = {"a": 1, "b": {"c": [1, 3, 4]}, "f": True}
    assert json_diff(a, b) == [
        {"path": "/b/c/1", "old": 2, "new": 3, "change": "changed"},
        {"path": "/b/c/2", "old": None, "new": 4, "change": "added"},
        {"path": "/d~1e", "old": "x", "new": None, "change": "removed"},
        {"path": "/f", "old": None, "new": True, "change": "added"}]


def test_regression_comparison(tmp_path, pj, profile):
    pdf = write_po(tmp_path / "po.pdf", lines=[("TC-100", "S", "1,200"), ("TC-100", "XS", "800"),
                                               ("TC-200", "L", "500")])
    truth = GroundTruth(document="po", customer="TESTCO", status="verified", labelled_by="test",
                        header={"poNumber": "T-1001", "poDate": "2026-12-01"},
                        lines=[{"productCode": "TC-100", "size": "S", "quantity": "1200"},
                               {"productCode": "TC-100", "size": "S", "quantity": "800"},
                               {"productCode": "TC-200", "size": "L", "quantity": "500"}])
    base = score(process(pdf, profile), truth)
    better = validate_profile_data(apply_suggestions(pj, [Suggestion(kind="dictionaryEntry", target="size",
                                                                     key="XS", value="S")]))
    cand = score(process(pdf, better), truth)
    # the unknown size makes line 2 unmatchable: all three of its fields count as wrong (missed + extra line)
    assert (metrics(base)["line_fields_correct"], metrics(base)["missed_lines"]) == (6, 1)
    assert (metrics(cand)["line_fields_correct"], metrics(cand)["missed_lines"]) == (9, 0)
    assert [(c["key"], c["kind"]) for c in compare(base, cand)] == [
        ("line 2/productCode", "improvement"), ("line 2/quantity", "improvement"), ("line 2/size", "improvement")]
    worse = validate_profile_data(apply_suggestions(pj, [Suggestion(kind="dictionaryEntry", target="size",
                                                                    key="L", value="XL")]))
    ch = compare(base, score(process(pdf, worse), truth))
    # line 3 no longer matches the truth line: its fields regress and one extra line appears
    assert [(c["key"], c["kind"], c["before"], c["after"]) for c in ch] == [
        ("line 3/productCode", "regression", "TC-200", None), ("line 3/quantity", "regression", "500", None),
        ("line 3/size", "regression", "L", None), ("extra lines", "regression", "1", "2")]
    assert compare(None, base) == []
