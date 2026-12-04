import copy
import json

import jsonschema
import pytest
from conftest import GLOBEX_PROFILE
from pydantic import ValidationError

from po_core.profiles import validate_profile_data
from po_core.profiles.model import Layout, ProfileStatus, RowArithmeticCheck


@pytest.fixture
def data() -> dict:
    return json.loads(GLOBEX_PROFILE.read_text(encoding="utf-8"))


def test_globex_profile_validates(data):
    p = validate_profile_data(data)
    assert p.customer_code == "GLOBEX"
    assert p.status == ProfileStatus.DRAFT
    assert p.line_table.layout == Layout.VARIANT_ROWS_WITH_CONTINUED_DESCRIPTION
    assert isinstance(p.validation.checks[0], RowArithmeticCheck)


def test_expression_string_rejected(data):
    # A.6 shows "rule": "a * b = c" for readability; the implementation must refuse expression strings.
    data["validation"]["checks"][0] = {"type": "rowArithmetic",
                                       "rule": "printedPackQty * printedPackageCount = quantity"}
    with pytest.raises((jsonschema.ValidationError, ValidationError)):
        validate_profile_data(data)


def test_unknown_check_type_rejected(data):
    data["validation"]["checks"].append({"type": "pythonExpression", "code": "__import__('os')"})
    with pytest.raises((jsonschema.ValidationError, ValidationError)):
        validate_profile_data(data)


def test_unknown_top_level_key_rejected(data):
    data["script"] = "rm -rf /"
    with pytest.raises((jsonschema.ValidationError, ValidationError)):
        validate_profile_data(data)


def test_unknown_column_target_rejected(data):
    data["lineTable"]["columns"]["Q'TY"] = "eval"
    with pytest.raises((jsonschema.ValidationError, ValidationError)):
        validate_profile_data(data)


@pytest.mark.parametrize("template", ["{productCode}-{os}", "no-placeholders"])
def test_bad_sku_template_rejected(data, template):
    data["skuRule"] = {"template": template}
    with pytest.raises(ValidationError):
        validate_profile_data(data)


def test_regex_strategy_requires_regex(data):
    data["header"]["incoterm"] = {"strategy": "regex", "type": "string"}
    with pytest.raises(ValidationError):
        validate_profile_data(data)


def test_overlong_regex_rejected(data):
    data["header"]["incoterm"]["regex"] = "a" * 500
    with pytest.raises((jsonschema.ValidationError, ValidationError)):
        validate_profile_data(data)


def test_dictionary_case_collision_rejected(data):
    data["dictionaries"]["colour"] = {"blue": "BLUE", "BLUE": "NAVY"}
    with pytest.raises(ValidationError):
        validate_profile_data(data)


def test_uom_column_requires_unit_meaning(data):
    d = copy.deepcopy(data)
    del d["lineTable"]["unitColumnMeaning"]
    with pytest.raises(ValidationError):
        validate_profile_data(d)


def test_size_matrix_requires_size_columns(data):
    data["lineTable"]["layout"] = "sizeMatrix"
    with pytest.raises(ValidationError):
        validate_profile_data(data)


def test_committed_schema_matches_model():
    from conftest import REPO

    from po_core.profiles import profile_json_schema

    committed = json.loads((REPO / "profiles" / "profile.schema.json").read_text(encoding="utf-8"))
    assert committed == profile_json_schema(), "regenerate with: po schema profiles/profile.schema.json"
