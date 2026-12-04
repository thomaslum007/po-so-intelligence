"""Customer dictionaries (§11.4): raw text -> canonical value. Unknown values are flagged, never
passed through as if normalized. Unconfirmed entries yield a value *and* a review problem."""

from __future__ import annotations

from collections.abc import Mapping

from po_core import issue_codes as ic
from po_core.normalize.outcome import Outcome, problem


def dict_key(raw: str, case_sensitive: bool) -> str:
    k = " ".join(raw.split())
    return k if case_sensitive else k.casefold()


def lookup(
    raw: str | None,
    entries: Mapping[str, object],
    *,
    case_sensitive: bool = False,
    dictionary: str,
) -> Outcome[str]:
    """``entries`` values are ``str`` or objects with ``value``/``confirmed``/``note`` (DictEntry)."""
    if raw is None or raw.strip() == "":
        return Outcome(None)
    wanted = dict_key(raw, case_sensitive)
    for key, entry in entries.items():
        if dict_key(key, case_sensitive) != wanted:
            continue
        rule = f"dictionary:{dictionary}[{key!r}]"
        if isinstance(entry, str):
            return Outcome(entry, rule=rule)
        value = entry.value  # type: ignore[attr-defined]
        if getattr(entry, "confirmed", True):
            return Outcome(value, rule=rule)
        note = getattr(entry, "note", None)
        return Outcome(
            value,
            rule=rule,
            problems=(problem(ic.DICTIONARY_ENTRY_UNCONFIRMED,
                              f"{dictionary} mapping '{key}' -> '{value}' is not yet confirmed"
                              + (f" ({note})" if note else ""),
                              dictionary=dictionary, raw=raw, value=value),),
        )
    return Outcome(
        None,
        problems=(problem(ic.UNKNOWN_DICTIONARY_VALUE, f"'{raw}' is not in the {dictionary} dictionary",
                          dictionary=dictionary, raw=raw),),
    )
