"""Header field rules (§10.1 step 2): label anchors (right / below), regex, region. Declarative only."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from po_core.documents.layout import TextRow
from po_core.documents.model import Word
from po_core.extraction.text import find_label, joined, provenance
from po_core.models import RawCell
from po_core.profiles.model import HeaderFieldRule, HeaderStrategy
from po_core.profiles.safe_regex import MAX_REGEX_INPUT as REGEX_MAX_INPUT  # chars per row for a regex

FIRST_GAP_MAX = 80.0  # pt between label and first value word
WORD_GAP_MAX = 18.0  # pt between consecutive value words; a larger gap ends the value
LINE_INDENT_TOL = 4.0  # pt: continuation lines must start at the value's x
COLON_GAP_MAX = 150.0  # pt between a label and a separate ':' word aligned in a colon column


def _is_colon(w: Word) -> bool:
    return w.norm.strip() == ":"


@dataclass
class PageRows:
    page: int
    rows: list[TextRow]


@dataclass
class HeaderValue:
    cell: RawCell
    prefix_type: str | None = None


def _take_run(words: Sequence[Word], start: int, first_gap_from: float | None) -> list[Word]:
    out: list[Word] = []
    prev_x1 = first_gap_from
    for w in words[start:]:
        limit = FIRST_GAP_MAX if not out else WORD_GAP_MAX
        if prev_x1 is not None and w.bbox.x0 - prev_x1 > limit:
            break
        out.append(w)
        prev_x1 = w.bbox.x1
    return out


def _continuation(page_rows: list[TextRow], row_idx: int, value_x0: float, skip: set[int]) -> list[list[Word]]:
    """Following rows whose first word starts at the value's x (indented under it), contiguous."""
    lines: list[list[Word]] = []
    prev = page_rows[row_idx]
    for j in range(row_idx + 1, len(page_rows)):
        if j in skip:
            break
        r = page_rows[j]
        height = max(prev.bottom - prev.top, 1.0)
        if r.top - prev.bottom > 1.5 * height:
            break
        first = r.words[0]
        if abs(first.bbox.x0 - value_x0) > LINE_INDENT_TOL and first.bbox.x0 < value_x0:
            break  # a word left of the value column: next label
        if first.bbox.x0 > value_x0 + 40:
            break
        lines.append(_take_run(r.words, 0, None))
        prev = r
    return lines


def _apply_prefixes(text: str, rule: HeaderFieldRule) -> tuple[str, str | None]:
    for prefix, dtype in rule.value_prefixes.items():
        if text[: len(prefix)].casefold() == prefix.casefold():
            return text[len(prefix):].lstrip(" :：-"), dtype
    return text, None


def _label(rule: HeaderFieldRule, pages: list[PageRows], skip: dict[int, set[int]], below: bool) -> HeaderValue | None:
    for pr in pages:
        for ri, row in enumerate(pr.rows):
            if ri in skip.get(pr.page, set()):
                continue
            for alias in rule.aliases:
                hit = find_label(row.words, alias)
                if hit is None:
                    continue
                label_words = row.words[hit.start:hit.end]
                if below:
                    if ri + 1 >= len(pr.rows):
                        continue
                    lx0, lx1 = label_words[0].bbox.x0, label_words[-1].bbox.x1
                    cand = [w for w in pr.rows[ri + 1].words if w.bbox.x1 >= lx0 - 5 and w.bbox.x0 <= lx1 + 50]
                    value_words = _take_run(cand, 0, None)
                    text = " ".join(w.text for w in value_words)
                else:
                    start, gap_from = hit.end, label_words[-1].bbox.x1
                    # Separated colon aligned in its own column ("RETD          : Target June"):
                    # the colon, not the label, anchors the value.
                    if (not hit.remainder and start < len(row.words) and _is_colon(row.words[start])
                            and row.words[start].bbox.x0 - gap_from <= COLON_GAP_MAX):
                        gap_from = row.words[start].bbox.x1
                        start += 1
                    value_words = _take_run(row.words, start, gap_from)
                    parts = ([hit.remainder] if hit.remainder else []) + [w.text for w in value_words]
                    text = " ".join(parts)
                    if rule.multiline and value_words:
                        for line in _continuation(pr.rows, ri, value_words[0].bbox.x0, skip.get(pr.page, set())):
                            value_words = value_words + line
                            text += "\n" + " ".join(w.text for w in line)
                if not text.strip():
                    continue
                text, dtype = _apply_prefixes(text, rule)
                ev = value_words or label_words
                return HeaderValue(RawCell(raw=text, provenance=provenance(ev, column=alias)), dtype)
    return None


def _regex(rule: HeaderFieldRule, pages: list[PageRows], skip: dict[int, set[int]]) -> HeaderValue | None:
    rx = re.compile(rule.regex or "")
    for pr in pages:
        for ri, row in enumerate(pr.rows):
            if ri in skip.get(pr.page, set()):
                continue
            text, spans = joined(row.words)
            m = rx.search(text[:REGEX_MAX_INPUT])
            if not m:
                continue
            g = "value" if "value" in rx.groupindex else 0
            s, e = m.span(g)
            ws = [w for w, (a, b) in zip(row.words, spans, strict=True) if a < e and b > s]
            return HeaderValue(RawCell(raw=m.group(g), provenance=provenance(ws or row.words, column="regex")))
    return None


def _region(rule: HeaderFieldRule, pages: list[PageRows]) -> HeaderValue | None:
    reg = rule.region
    assert reg is not None
    for pr in pages:
        if pr.page != reg.page:
            continue
        ws = [w for r in pr.rows for w in r.words
              if reg.x0 <= (w.bbox.x0 + w.bbox.x1) / 2 <= reg.x1
              and reg.top <= (w.bbox.top + w.bbox.bottom) / 2 <= reg.bottom]
        if ws:
            return HeaderValue(RawCell(raw=" ".join(w.text for w in ws), provenance=provenance(ws, column="region")))
    return None


def extract_field(rule: HeaderFieldRule, pages: list[PageRows], skip: dict[int, set[int]]) -> HeaderValue | None:
    match rule.strategy:
        case HeaderStrategy.LABEL_RIGHT:
            return _label(rule, pages, skip, below=False)
        case HeaderStrategy.LABEL_BELOW:
            return _label(rule, pages, skip, below=True)
        case HeaderStrategy.REGEX:
            return _regex(rule, pages, skip)
        case HeaderStrategy.REGION:
            return _region(rule, pages)
        case HeaderStrategy.TOTAL_ROW:
            return None  # filled by the table parser
    raise AssertionError(rule.strategy)
