"""Declarative product-code transforms (§11.4) and SKU key composition (§14.2)."""

from __future__ import annotations

import re
from collections.abc import Mapping

from po_core import issue_codes as ic
from po_core.normalize.outcome import Outcome, problem
from po_core.profiles.model import CodeTransform


def transform_code(raw: str | None, t: CodeTransform) -> Outcome[str]:
    if raw is None or raw.strip() == "":
        return Outcome(None)
    s = raw.strip()
    steps: list[str] = []
    if t.remove_whitespace:
        s = re.sub(r"\s+", "", s)
        steps.append("removeWhitespace")
    for p in t.strip_prefix:
        if s.startswith(p):
            s = s[len(p):]
            steps.append(f"stripPrefix({p!r})")
            break
    for suf in t.strip_suffix:
        if s.endswith(suf):
            s = s[: -len(suf)]
            steps.append(f"stripSuffix({suf!r})")
            break
    if t.case == "upper":
        s = s.upper()
        steps.append("upper")
    elif t.case == "lower":
        s = s.lower()
        steps.append("lower")
    if t.zero_pad and s.isdigit() and len(s) < t.zero_pad:
        s = s.zfill(t.zero_pad)
        steps.append(f"zeroPad({t.zero_pad})")
    s = s.strip()
    if not s:
        return Outcome(None)  # e.g. "#" alone: treated as missing; the required-field check reports it
    return Outcome(s, rule="code:" + ",".join(steps) if steps else "code:identity")


_PLACEHOLDER = re.compile(r"\{([A-Za-z]+)\}")


def compose_sku(template: str, values: Mapping[str, str | None]) -> Outcome[str]:
    missing = [name for name in _PLACEHOLDER.findall(template) if not values.get(name)]
    if missing:
        return Outcome(None, problems=(problem(ic.SKU_COMPONENT_MISSING,
                                               f"cannot build SKU key: missing {', '.join(missing)}",
                                               missing=missing),))
    return Outcome(_PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), template), rule=f"sku:{template}")
