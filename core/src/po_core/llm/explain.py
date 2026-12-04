"""LLM explanations of validation issues (§15.1): plain-language help for the reviewer, labelled as LLM output.

The model sees only the issue and the cells it involves (raw and normalized values), never the whole document,
and the answer is text for a person: it is never applied to the order.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from po_core.llm.client import GUARD, LLMClient, untrusted_block
from po_core.models import Cell, Order, ValidationIssue

SYSTEM = GUARD + (
    " Task: explain to an order-entry clerk, in at most four short sentences, what this validation issue on a "
    "purchase order means and what to check on the paper document. Do not state the correct value; suggest at most "
    "three concrete checks."
)
SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["explanation", "checks"],
    "properties": {"explanation": {"type": "string", "minLength": 1, "maxLength": 700},
                   "checks": {"type": "array", "maxItems": 3, "items": {"type": "string", "maxLength": 200}}}}


class Explanation(BaseModel):
    explanation: str
    checks: list[str]
    model: str
    source: str = "llm"  # always shown labelled as LLM output


def _cell(c: Cell | None) -> dict[str, Any] | None:
    if c is None:
        return None
    return {"printed": c.raw, "normalized": None if c.value is None else str(c.value),
            "page": c.provenance.page if c.provenance else None}


def involved(order: Order, issue: ValidationIssue) -> dict[str, Any]:
    """Only the cells the issue is about: its field(s) on its line, or its header field(s)."""
    ln = next((x for x in order.lines if x.line_no == issue.line_no), None) if issue.line_no is not None else None
    return cells_for(issue, order.header.cells, None if ln is None else ln.cells)


def cells_for(issue: ValidationIssue, header: dict[str, Cell], line: dict[str, Cell] | None) -> dict[str, Any]:
    fields = [issue.field] if issue.field else []
    fields += [f for f in issue.evidence.get("fields", []) if isinstance(f, str) and f not in fields]
    if issue.line_no is not None:
        if line is None:
            return {}
        keys = fields or list(line)
        return {f"line {issue.line_no} {k}": _cell(line.get(k)) for k in keys[:8]}
    return {k: _cell(header.get(k)) for k in fields[:8]}


def explain(client: LLMClient, issue: ValidationIssue, cells: dict[str, Any]) -> Explanation:
    """``cells``: the involved cells only (``involved(order, issue)``, or the same shape from stored JSON)."""
    facts = {"code": issue.code, "severity": str(issue.severity), "blocking": issue.blocking,
             "message": issue.message, "recommendedAction": issue.recommended_action}
    block, _ = untrusted_block(json.dumps(cells, ensure_ascii=False, indent=1).splitlines(), 4000)
    user = (f"Validation issue (from the system, trusted):\n{json.dumps(facts, ensure_ascii=False)}\n"
            f"Cells involved, as printed on the customer document:\n{block}")
    a = client.chat_json(SYSTEM, user, SCHEMA, timeout=300)
    return Explanation(explanation=a["explanation"].strip(), checks=[c.strip() for c in a["checks"] if c.strip()],
                       model=client.model)
