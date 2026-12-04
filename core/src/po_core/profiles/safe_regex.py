"""Profile regexes without catastrophic backtracking (§20: "regex rules run with length limits and timeouts").

Python's ``re`` cannot be interrupted, so instead of a timeout every profile regex is checked when the profile is
validated, and it only ever runs on a bounded piece of text:
- rejected: backreferences (``\\1``, ``(?P=name)``), and a repeat (``*``, ``+``, ``{m,n}`` with n > 1) whose body
  itself contains a repeat or an alternation, the shapes behind exponential backtracking (``(a+)+``, ``(a|aa)*``);
- every match runs on at most ``MAX_REGEX_INPUT`` characters (``bounded``).
The worker's task timeout (ADR-005) remains the last line of defence.
"""

from __future__ import annotations

import re

try:  # Python 3.11+
    from re import _constants as _c
    from re import _parser as _p
except ImportError:  # pragma: no cover - older Pythons
    import sre_constants as _c  # type: ignore[no-redef]
    import sre_parse as _p  # type: ignore[no-redef]

MAX_REGEX_INPUT = 2000  # characters of one row or cell
_REPEATS = {_c.MAX_REPEAT, _c.MIN_REPEAT, getattr(_c, "POSSESSIVE_REPEAT", _c.MAX_REPEAT)}


class UnsafeRegex(ValueError):
    pass


def _walk(items, inside_repeat: bool) -> None:
    for op, av in items:
        if op in (_c.GROUPREF, getattr(_c, "GROUPREF_EXISTS", None)):
            raise UnsafeRegex("backreferences are not allowed in profile regexes")
        if op in _REPEATS:
            _lo, hi, body = av
            many = hi == _c.MAXREPEAT or hi > 1
            if inside_repeat and many:
                raise UnsafeRegex("nested repetition (like (a+)+) is not allowed in profile regexes")
            _walk(body, inside_repeat or many)
        elif op == _c.BRANCH:
            if inside_repeat:
                raise UnsafeRegex("alternation inside a repetition (like (a|b)+) is not allowed in profile regexes; "
                                  "use a character class")
            for branch in av[1]:
                _walk(branch, inside_repeat)
        elif op == _c.SUBPATTERN:
            _walk(av[-1], inside_repeat)
        elif op in (_c.ASSERT, _c.ASSERT_NOT):
            _walk(av[1], inside_repeat)
        elif op == getattr(_c, "ATOMIC_GROUP", None):
            _walk(av, inside_repeat)


def check(pattern: str) -> str:
    """Compile-check ``pattern`` and reject backtracking-prone shapes. Returns the pattern."""
    re.compile(pattern)
    _walk(_p.parse(pattern), False)
    return pattern


def bounded(text: str) -> str:
    return text[:MAX_REGEX_INPUT]
