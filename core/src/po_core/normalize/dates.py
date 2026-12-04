"""Dates (§11.1) and non-date delivery terms (§11.2).

Only profile-approved formats are tried. Two-digit years need an explicit policy. If more than
one format yields a different valid date, the result is ambiguous and goes to review; day and month
are never swapped silently.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from po_core import issue_codes as ic
from po_core.normalize.dictionaries import lookup
from po_core.normalize.outcome import Outcome, problem

_MONTHS_ABBR = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MONTHS_FULL = ["january", "february", "march", "april", "may", "june", "july", "august",
                "september", "october", "november", "december"]

# Longest tokens first so "YYYY" wins over "YY", "Month" over "Mon", "MM" over "M".
_TOKENS: list[tuple[str, str, str]] = [
    ("YYYY", "y4", r"\d{4}"),
    ("YY", "y2", r"\d{2}"),
    ("Month", "mfull", r"[A-Za-z]{3,9}"),
    ("Mon", "mabbr", r"[A-Za-z]{3}"),
    ("MM", "m", r"\d{2}"),
    ("M", "m", r"\d{1,2}"),
    ("DD", "d", r"\d{2}"),
    ("D", "d", r"\d{1,2}"),
]


@lru_cache(maxsize=256)
def _compile(fmt: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(fmt):
        for token, group, pattern in _TOKENS:
            if fmt.startswith(token, i):
                out.append(f"(?P<{group}>{pattern})")
                i += len(token)
                break
        else:
            ch = fmt[i]
            out.append(r"\s*" if ch == " " else re.escape(ch))
            i += 1
    return re.compile("".join(out), re.IGNORECASE)


def _year(m: re.Match[str], two_digit_year: str | None) -> int | None:
    if m.groupdict().get("y4"):
        return int(m["y4"])
    yy = int(m["y2"])
    if two_digit_year == "20YY":
        return 2000 + yy
    if two_digit_year == "19YY":
        return 1900 + yy
    return None


def _month(m: re.Match[str]) -> int | None:
    g = m.groupdict()
    if g.get("m"):
        return int(g["m"])
    if g.get("mabbr"):
        name = g["mabbr"].lower()
        return _MONTHS_ABBR.index(name) + 1 if name in _MONTHS_ABBR else None
    if g.get("mfull"):
        name = g["mfull"].lower()
        return _MONTHS_FULL.index(name) + 1 if name in _MONTHS_FULL else None
    return None


def parse_date(raw: str | None, formats: list[str] | tuple[str, ...], two_digit_year: str | None) -> Outcome[date]:
    if raw is None or raw.strip() == "":
        return Outcome(None)
    if not formats:
        return Outcome(None, problems=(problem(ic.DATE_FORMAT_NOT_CONFIGURED,
                                               "no date formats configured in profile", raw=raw),))
    s = " ".join(raw.split())
    valid: dict[date, str] = {}
    invalid: list[str] = []
    needs_year_policy = False

    for fmt in formats:
        m = _compile(fmt).fullmatch(s)
        if not m:
            continue
        year = _year(m, two_digit_year)
        month = _month(m)
        if year is None:
            needs_year_policy = True
            continue
        if month is None:
            invalid.append(fmt)
            continue
        try:
            d = date(year, month, int(m["d"]))
        except ValueError:
            invalid.append(fmt)
            continue
        valid.setdefault(d, fmt)

    if len(valid) == 1:
        (d, fmt), = valid.items()
        rule = f"date({fmt}" + (f",{two_digit_year})" if "YY" in fmt and "YYYY" not in fmt else ")")
        return Outcome(d, rule=rule)
    if len(valid) > 1:
        cands = {fmt: d.isoformat() for d, fmt in valid.items()}
        return Outcome(None, problems=(problem(ic.DATE_AMBIGUOUS,
                                               f"'{raw}' matches several formats with different dates",
                                               raw=raw, candidates=cands),))
    if needs_year_policy:
        return Outcome(None, problems=(problem(ic.DATE_TWO_DIGIT_YEAR_POLICY_MISSING,
                                               f"'{raw}' has a two-digit year and no policy is configured",
                                               raw=raw),))
    if invalid:
        return Outcome(None, problems=(problem(ic.DATE_INVALID, f"'{raw}' is not a real calendar date",
                                               raw=raw, formats=invalid),))
    return Outcome(None, problems=(problem(ic.DATE_UNPARSEABLE, f"'{raw}' matches no configured date format",
                                           raw=raw, formats=list(formats)),))


_DATE_LIKE = re.compile(
    r"\d{1,4}\s*[-/.]\s*(?:\d{1,2}|[A-Za-z]{3,9})\s*[-/.]\s*\d{2,4}"
    r"|\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{2,4}"
    r"|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{2,4}"
)


@dataclass(frozen=True)
class DateOrTerm:
    date: date | None
    term: str | None  # raw term text, e.g. "Shortest Delivery Time"
    term_code: str | None  # via profile deliveryTerm dictionary, e.g. "ASAP"


def parse_date_or_term(
    raw: str | None,
    formats: list[str] | tuple[str, ...],
    two_digit_year: str | None,
    term_dictionary: Mapping[str, object] | None = None,
    case_sensitive: bool = False,
) -> Outcome[DateOrTerm]:
    """Delivery fields: a date, or a non-date term that is stored as text and flagged (§11.2)."""
    if raw is None or raw.strip() == "":
        return Outcome(None)
    d = parse_date(raw, formats, two_digit_year)
    if d.value is not None:
        return Outcome(DateOrTerm(d.value, None, None), rule=d.rule)
    if _DATE_LIKE.search(raw):
        return Outcome(None, problems=d.problems)  # looks like a date but failed: a date problem, not a term

    term = " ".join(raw.split())
    code = None
    rule = "deliveryTerm"
    extra: tuple = ()
    if term_dictionary:
        hit = lookup(term, term_dictionary, case_sensitive=case_sensitive, dictionary="deliveryTerm")
        if hit.value is not None:
            code, rule = hit.value, hit.rule
            extra = hit.problems  # e.g. an unconfirmed term mapping must stay visible
    return Outcome(
        DateOrTerm(None, term, code),
        rule=rule,
        problems=(problem(ic.DELIVERY_NOT_A_DATE, f"delivery requirement '{term}' is not a date",
                          raw=raw, term=term, termCode=code), *extra),
    )
