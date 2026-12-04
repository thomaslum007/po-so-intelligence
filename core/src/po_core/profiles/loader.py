"""Load, validate and export the JSON Schema for customer profiles (§8.3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema

from po_core.profiles.model import Profile

MAX_PROFILE_BYTES = 1_000_000


def profile_json_schema() -> dict[str, Any]:
    schema = Profile.model_json_schema(by_alias=True, mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "PO/SO Intelligence customer profile"
    return schema


def validate_profile_data(data: dict[str, Any]) -> Profile:
    """Validate against the exported JSON Schema, then build the typed model.
    Both must pass; the model adds cross-field rules the schema cannot express."""
    jsonschema.Draft202012Validator(profile_json_schema()).validate(data)
    return Profile.model_validate(data)


def profile_problems(data: Any, limit: int = 100) -> list[dict[str, str]]:
    """All problems for the editor, each ``{"path": "/a/0/b", "message": ...}``; empty when the profile is valid.
    Schema errors come first; the model's cross-field rules are checked only when the schema passes."""
    from pydantic import ValidationError

    if not isinstance(data, dict):
        return [{"path": "", "message": "a profile must be a JSON object"}]
    out = [{"path": "/" + "/".join(str(p) for p in e.absolute_path), "message": e.message}
           for e in sorted(jsonschema.Draft202012Validator(profile_json_schema()).iter_errors(data),
                           key=lambda e: list(map(str, e.absolute_path)))]
    if not out:
        try:
            Profile.model_validate(data)
        except ValidationError as e:
            out = [{"path": "/" + "/".join(str(p) for p in err["loc"]), "message": err["msg"]} for err in e.errors()]
    return out[:limit]


def load_profile(path: str | Path) -> Profile:
    p = Path(path)
    if p.stat().st_size > MAX_PROFILE_BYTES:
        raise ValueError(f"profile file too large: {p}")
    return validate_profile_data(json.loads(p.read_text(encoding="utf-8")))


def write_schema(path: str | Path) -> None:
    Path(path).write_text(json.dumps(profile_json_schema(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
