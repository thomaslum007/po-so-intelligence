"""Label matching and geometry helpers for extraction. Matching uses NFKC + casefold; raw text is
never altered (it stays in the Word for evidence)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from po_core.documents.model import Word, norm_text
from po_core.models import BBox, ExtractionMethod, Provenance

_TRIM = ":.："


def key(s: str) -> str:
    """Comparison key: NFKC, casefold, trailing ':'/'.' removed."""
    return norm_text(s).casefold().strip().rstrip(_TRIM).strip()


def alias_tokens(alias: str) -> list[str]:
    return [k for k in (key(t) for t in norm_text(alias).split()) if k]


@dataclass(frozen=True)
class LabelHit:
    start: int  # index of first label word
    end: int  # index after last label word
    remainder: str | None = None  # value text glued to the label word ("SHIPMENT:ETD" -> "ETD")


def find_label(words: Sequence[Word], alias: str, start_at: int = 0, used: set[int] | None = None) -> LabelHit | None:
    toks = alias_tokens(alias)
    if not toks:
        return None
    n = len(toks)
    used = used or set()
    for i in range(start_at, len(words) - n + 1):
        if any(j in used for j in range(i, i + n)):
            continue
        if all(key(words[i + k].norm) == toks[k] for k in range(n)):
            return LabelHit(i, i + n)
        if n == 1:
            # Glued form: label and value in one word, separated by a colon ("REMARKS:Special").
            cf = words[i].norm.casefold()
            pref = toks[0] + ":"
            if cf.startswith(pref) and len(cf) > len(pref):
                return LabelHit(i, i + 1, words[i].norm[len(pref):].strip())
    return None


def union(words: Sequence[Word]) -> BBox:
    return BBox(x0=min(w.bbox.x0 for w in words), top=min(w.bbox.top for w in words),
                x1=max(w.bbox.x1 for w in words), bottom=max(w.bbox.bottom for w in words))


def provenance(words: Sequence[Word], *, table_row: int | None = None, column: str | None = None) -> Provenance:
    src = words[0].source if words else "nativePdf"
    method = ExtractionMethod.OCR if src == "ocr" else ExtractionMethod.NATIVE_PDF
    return Provenance(method=method, page=words[0].page if words else None,
                      bbox=union(words) if words else None, table_row=table_row, column=column)


TOUCH_GAP = 0.6  # pt: words closer than this on the same line are one token split by the PDF writer


def cell_text(words: Sequence[Word]) -> str:
    """Raw text of a cell. Words that touch on the same line are glued without a space: some PDF
    writers emit '1,820' as '1' + ',820' (two text runs, zero gap). Anything with a real gap keeps
    its space, so '9,800 boxes' stays two tokens."""
    out = ""
    prev: Word | None = None
    for w in words:
        if prev is not None:
            same_line = abs(w.bbox.top - prev.bbox.top) < 0.5 * max(prev.bbox.bottom - prev.bbox.top, 1.0)
            out += "" if same_line and -TOUCH_GAP < w.bbox.x0 - prev.bbox.x1 < TOUCH_GAP else " "
        out += w.text
        prev = w
    return out


def joined(words: Sequence[Word]) -> tuple[str, list[tuple[int, int]]]:
    """Join word norms with single spaces; return text and per-word (start, end) char spans."""
    parts, spans, pos = [], [], 0
    for w in words:
        spans.append((pos, pos + len(w.norm)))
        parts.append(w.norm)
        pos += len(w.norm) + 1
    return " ".join(parts), spans
