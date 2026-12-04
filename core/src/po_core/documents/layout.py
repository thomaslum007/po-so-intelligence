"""Geometry helpers shared by extraction: reading order and row clustering (§10.1 step 5)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from statistics import median

from po_core.documents.model import Word


@dataclass
class TextRow:
    words: list[Word] = field(default_factory=list)

    @property
    def top(self) -> float:
        return min(w.bbox.top for w in self.words)

    @property
    def bottom(self) -> float:
        return max(w.bbox.bottom for w in self.words)

    @property
    def center(self) -> float:
        return median((w.bbox.top + w.bbox.bottom) / 2 for w in self.words)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def norm(self) -> str:
        return " ".join(w.norm for w in self.words)


def cluster_rows(words: Iterable[Word], tolerance: float | None = None) -> list[TextRow]:
    """Group words into visual rows by vertical centre, then sort each row left to right.

    Excel-generated PDFs emit words out of order and words in one row can differ by ~1pt in top
    (font size differences). Default tolerance is 45% of the median word height.
    """
    ws = list(words)
    if not ws:
        return []
    if tolerance is None:
        tolerance = 0.45 * median(w.bbox.bottom - w.bbox.top for w in ws)

    rows: list[TextRow] = []
    for w in sorted(ws, key=lambda w: ((w.bbox.top + w.bbox.bottom) / 2, w.bbox.x0)):
        c = (w.bbox.top + w.bbox.bottom) / 2
        if rows and abs(c - rows[-1].center) <= tolerance:
            rows[-1].words.append(w)
        else:
            rows.append(TextRow([w]))
    for r in rows:
        r.words.sort(key=lambda w: w.bbox.x0)
    return rows
