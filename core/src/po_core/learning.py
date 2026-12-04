"""Controlled learning (§17) and regression comparison (§23.3).

Suggestions are proposals derived from confirmed corrections or from teach-by-clicking (§16.4). They are never
applied automatically: an administrator approves a selection, which produces new profile JSON (a new draft version,
validated like any other). Everything here is deterministic.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from po_core.normalize.dictionaries import dict_key
from po_core.profiles.model import FieldType, HeaderField, HeaderFieldRule, HeaderStrategy, Profile
from po_core.scoring import DocScore

DICTIONARY_FIELDS = {"colour": "colour", "size": "size", "uom": "uom"}  # line field -> dictionary name
SuggestionKind = Literal["dictionaryEntry", "headerAlias", "headerRegion"]


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: SuggestionKind
    target: str  # dictionary name, or header field
    key: str | None = None  # dictionary key (raw text) or alias text
    value: Any = None  # dictionary value, or region {page, x0, top, x1, bottom}
    replaces: Any = None  # the current dictionary value / header strategy, if any (for the admin)

    def fingerprint(self) -> str:
        """Same change = same fingerprint, so evidence from many orders is grouped on one suggestion."""
        k = self.key if self.key is None else " ".join(self.key.split()).casefold()
        body = json.dumps([self.kind, self.target, k, self.value], sort_keys=True, default=str)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]

    def describe(self) -> str:
        if self.kind == "dictionaryEntry":
            was = f" (now '{self.replaces}')" if self.replaces is not None else ""
            return f"{self.target} dictionary: '{self.key}' → '{self.value}'{was}"
        if self.kind == "headerAlias":
            return f"header {self.target}: add label '{self.key}'"
        v = self.value
        return (f"header {self.target}: read from page {v['page']} region "
                f"({v['x0']:.0f}, {v['top']:.0f}) – ({v['x1']:.0f}, {v['bottom']:.0f})")


# ---------------------------------------------------------------------------
# Suggestions from confirmed corrections
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfirmedEdit:
    """One cell of an approved order that a reviewer corrected: what the document said, what was approved."""

    field: str
    original_raw: str | None
    approved_value: Any


def _current(entries: dict[str, Any], raw: str, case_sensitive: bool) -> tuple[str | None, Any]:
    want = dict_key(raw, case_sensitive)
    for k, v in entries.items():
        if dict_key(k, case_sensitive) == want:
            return k, (v if isinstance(v, str) else getattr(v, "value", v))
    return None, None


def dictionary_suggestions(edits: Iterable[ConfirmedEdit], profile: Profile) -> list[Suggestion]:
    """A corrected colour/size/UOM whose document text was not mapped to the approved value becomes a dictionary
    suggestion. Values that are already mapped that way, and empty document text, give nothing."""
    out: dict[str, Suggestion] = {}
    d = profile.dictionaries
    for e in edits:
        name = DICTIONARY_FIELDS.get(e.field)
        if name is None or not e.original_raw or not e.original_raw.strip() or e.approved_value in (None, ""):
            continue
        raw = " ".join(e.original_raw.split())
        value = str(e.approved_value)
        _, now = _current(getattr(d, name), raw, d.case_sensitive)
        if now == value:
            continue
        s = Suggestion(kind="dictionaryEntry", target=name, key=raw, value=value, replaces=now)
        out.setdefault(s.fingerprint(), s)
    return list(out.values())


# ---------------------------------------------------------------------------
# Teach by clicking (§16.4)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Box:
    page: int
    x0: float
    top: float
    x1: float
    bottom: float


@dataclass(frozen=True)
class PageWord:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float


def words_in(box: Box, words: Sequence[PageWord]) -> list[PageWord]:
    """Words whose centre lies in the box, in reading order."""
    ws = [w for w in words if box.x0 <= (w.x0 + w.x1) / 2 <= box.x1 and box.top <= (w.top + w.bottom) / 2 <= box.bottom]
    return sorted(ws, key=lambda w: (round(w.top / 3), w.x0))


LABEL_GAP_MAX = 60.0  # pt between the label and the value box
WORD_GAP_MAX = 12.0  # pt between words of one label
LABEL_WORDS_MAX = 6


def label_left_of(box: Box, words: Sequence[PageWord]) -> str | None:
    """The words directly left of the box on the same text line (a label such as 'PO No.:'), if any."""
    inside = words_in(box, words)
    if not inside:
        return None
    first = inside[0]
    mid = (first.top + first.bottom) / 2
    row = sorted((w for w in words if w.top <= mid <= w.bottom and w.x1 <= first.x0 + 1 and w not in inside),
                 key=lambda w: w.x1, reverse=True)
    label: list[PageWord] = []
    edge = first.x0
    for w in row:
        if edge - w.x1 > (LABEL_GAP_MAX if not label else WORD_GAP_MAX) or len(label) >= LABEL_WORDS_MAX:
            break
        label.insert(0, w)
        edge = w.x0
    text = " ".join(w.text for w in label).strip().rstrip(":：").strip()
    return text or None


DEFAULT_TYPES = {"poDate": FieldType.DATE, "delivery": FieldType.DATE_OR_TERM,
                 "printedTotalQuantity": FieldType.DECIMAL, "printedTotalPackages": FieldType.DECIMAL,
                 "printedTotalAmount": FieldType.DECIMAL, "printedLineCount": FieldType.INTEGER}


def header_suggestion(field: str, box: Box, words: Sequence[PageWord], profile: Profile) -> Suggestion:
    """Teach a header field from a box: a label alias when a label sits left of the box and the field is read by
    label (or has no rule yet), otherwise a fixed page region."""
    hf = HeaderField(field)  # ValueError for unknown fields
    rule = profile.header.get(hf)
    label = label_left_of(box, words)
    by_label = rule is None or rule.strategy in (HeaderStrategy.LABEL_RIGHT, HeaderStrategy.LABEL_BELOW)
    known = rule is not None and any(dict_key(a, False) == dict_key(label or "", False) for a in rule.aliases)
    if label and by_label and not known:
        return Suggestion(kind="headerAlias", target=field, key=label,
                          replaces=None if rule is None else list(rule.aliases))
    pad = 2.0
    region = {"page": box.page, "x0": round(box.x0 - pad, 1), "top": round(box.top - pad, 1),
              "x1": round(box.x1 + pad, 1), "bottom": round(box.bottom + pad, 1)}
    return Suggestion(kind="headerRegion", target=field, value=region,
                      replaces=None if rule is None else str(rule.strategy))


# ---------------------------------------------------------------------------
# Applying approved suggestions -> new profile JSON
# ---------------------------------------------------------------------------


def apply_suggestions(profile_json: dict[str, Any], suggestions: Sequence[Suggestion]) -> dict[str, Any]:
    """New profile JSON (camelCase, as stored) with the suggestions applied. ValueError on conflicting ones."""
    data = copy.deepcopy(profile_json)
    seen: dict[tuple[str, str, str], Any] = {}
    case_sensitive = bool(data.get("dictionaries", {}).get("caseSensitive", False))
    for s in suggestions:
        if s.kind == "dictionaryEntry":
            sk = (s.kind, s.target, dict_key(s.key or "", case_sensitive))
            if sk in seen and seen[sk] != s.value:
                raise ValueError(f"two suggestions map {s.target} '{s.key}' to different values")
            seen[sk] = s.value
            dictionary = data.setdefault("dictionaries", {}).setdefault(s.target, {})
            for k in [k for k in dictionary if dict_key(k, case_sensitive) == sk[2]]:
                del dictionary[k]
            dictionary[s.key] = s.value
            continue
        sk = (s.kind, s.target, "")
        if s.kind == "headerRegion" and sk in seen and seen[sk] != s.value:
            raise ValueError(f"two different regions suggested for header {s.target}")
        seen[sk] = s.value
        rule = data.setdefault("header", {}).get(s.target)
        if rule is None:
            rule = {"type": str(DEFAULT_TYPES.get(s.target, FieldType.STRING))}
        rule = dict(rule)
        if s.kind == "headerAlias":
            aliases = list(rule.get("aliases", []))
            if not any(dict_key(a, False) == dict_key(s.key or "", False) for a in aliases):
                aliases.append(s.key)
            rule["aliases"] = aliases
            rule.setdefault("strategy", str(HeaderStrategy.LABEL_RIGHT))
        else:
            rule["strategy"] = str(HeaderStrategy.REGION)
            rule["region"] = dict(s.value)
        HeaderFieldRule.model_validate(rule)
        data["header"][s.target] = rule
    return data


# ---------------------------------------------------------------------------
# Version comparison
# ---------------------------------------------------------------------------


def json_diff(a: Any, b: Any, path: str = "") -> list[dict[str, Any]]:
    """Differences between two JSON documents as ``{path, old, new}`` (JSON Pointer paths). Lists compare by index."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b), key=str):
            p = f"{path}/{str(k).replace('~', '~0').replace('/', '~1')}"
            if k not in a:
                out.append({"path": p, "old": None, "new": b[k], "change": "added"})
            elif k not in b:
                out.append({"path": p, "old": a[k], "new": None, "change": "removed"})
            else:
                out += json_diff(a[k], b[k], p)
        return out
    if isinstance(a, list) and isinstance(b, list):
        out = []
        for i in range(max(len(a), len(b))):
            p = f"{path}/{i}"
            if i >= len(a):
                out.append({"path": p, "old": None, "new": b[i], "change": "added"})
            elif i >= len(b):
                out.append({"path": p, "old": a[i], "new": None, "change": "removed"})
            else:
                out += json_diff(a[i], b[i], p)
        return out
    return [] if a == b else [{"path": path or "/", "old": a, "new": b, "change": "changed"}]


# ---------------------------------------------------------------------------
# Regression comparison (§23.3)
# ---------------------------------------------------------------------------


def metrics(ds: DocScore) -> dict[str, Any]:
    h, hn = ds.header_acc
    lf, lfn = ds.line_field_acc
    return {"header_correct": h, "header_scored": hn, "line_fields_correct": lf, "line_fields_scored": lfn,
            "lines_all_correct": ds.lines_all_correct, "truth_lines": ds.truth_lines,
            "extracted_lines": ds.extracted_lines, "missed_lines": len(ds.missed_lines),
            "extra_lines": len(ds.extra_lines), "silent_errors": len(ds.silent_errors),
            "blocking_issues": ds.blocking_issues}


def field_results(ds: DocScore) -> dict[str, dict[str, Any]]:
    return {f"{f.scope}/{f.field}": {"truth": f.truth, "got": None if f.got is None else str(f.got),
                                     "correct": f.correct, "flagged": f.flagged} for f in ds.fields}


def compare(baseline: DocScore | None, candidate: DocScore) -> list[dict[str, Any]]:
    """Per scored field: ``regression`` (right before, wrong now), ``improvement`` (the reverse). A line missed
    now shows up as its fields; more unexpected (extra) lines than before is one more regression."""
    if baseline is None:
        return []
    b, c = field_results(baseline), field_results(candidate)
    out = []
    for k in sorted(set(b) | set(c)):
        was, now = b.get(k, {}).get("correct"), c.get(k, {}).get("correct")
        if was is True and now is False:
            out.append({"key": k, "kind": "regression", "truth": c[k]["truth"], "before": b[k]["got"],
                        "after": c[k]["got"], "flagged": c[k]["flagged"]})
        elif was is False and now is True:
            out.append({"key": k, "kind": "improvement", "truth": c[k]["truth"], "before": b[k]["got"],
                        "after": c[k]["got"]})
    if len(candidate.extra_lines) > len(baseline.extra_lines):
        out.append({"key": "extra lines", "kind": "regression", "truth": None,
                    "before": str(len(baseline.extra_lines)), "after": str(len(candidate.extra_lines)),
                    "flagged": False})
    return out
