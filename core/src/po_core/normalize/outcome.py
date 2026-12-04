from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from po_core.models import Problem


@dataclass(frozen=True)
class Outcome[T]:
    """Result of a deterministic normalization step. ``value`` is None when the step could not
    produce a trustworthy value; ``problems`` explains why. A value *with* problems is possible
    (e.g. an unconfirmed dictionary entry) and must still go to review."""

    value: T | None
    rule: str | None = None
    problems: tuple[Problem, ...] = ()

    @property
    def ok(self) -> bool:
        return self.value is not None and not self.problems


def problem(code: str, detail: str, **data: Any) -> Problem:
    return Problem(code=code, detail=detail, data=data)
