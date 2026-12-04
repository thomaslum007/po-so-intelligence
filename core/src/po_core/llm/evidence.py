"""Evidence check (§15.2 "never invent values"): an LLM value is kept only if its text is printed in the document.

Matching uses the document's own words: the value must equal a run of consecutive words on one row (compared in
NFKC form with collapsed whitespace, case-insensitive), or be the text of part of a single word only when that word
is a "label: value" pair. The words found give the value's page and box, so the reviewer sees where it came from.
"""

from __future__ import annotations

from dataclasses import dataclass

from po_core.documents import TextRow, Word, cluster_rows, norm_text
from po_core.documents.model import ParsedDocument
from po_core.models import BBox, ExtractionMethod, Provenance

MAX_RUN = 12


def _key(s: str) -> str:
    return norm_text(s).casefold()


@dataclass(frozen=True)
class Found:
    page: int
    words: tuple[Word, ...]
    row: int = 0  # index into DocumentText.rows

    @property
    def provenance(self) -> Provenance:
        ws = self.words
        return Provenance(method=ExtractionMethod.LLM, page=self.page,
                          bbox=BBox(x0=min(w.bbox.x0 for w in ws), top=min(w.bbox.top for w in ws),
                                    x1=max(w.bbox.x1 for w in ws), bottom=max(w.bbox.bottom for w in ws)))


class DocumentText:
    """Rows of a parsed document, for prompts and for the evidence check."""

    def __init__(self, doc: ParsedDocument, pages: list[int] | None = None):
        self.rows: list[tuple[int, TextRow]] = [(p.number, r) for p in doc.pages
                                               if pages is None or p.number in pages
                                               for r in cluster_rows(p.words)]

    def numbered(self, limit: int | None = None) -> list[str]:
        return [f"r{i} | {r.text}" for i, (_, r) in enumerate(self.rows[:limit], start=1)]

    def row(self, n: int) -> tuple[int, TextRow] | None:
        return self.rows[n - 1] if 1 <= n <= len(self.rows) else None

    def find(self, value: str | None, near: int | None = None, window: int = 1) -> Found | None:
        """The first place ``value`` is printed; with ``near``, only within ``window`` rows of that row index
        (the values of one order line must come from the same printed row, not from a note elsewhere)."""
        if value is None or not value.strip():
            return None
        want = _key(value)
        for idx, (page, row) in enumerate(self.rows):
            if near is not None and abs(idx - near) > window:
                continue
            ws = row.words
            for i in range(len(ws)):
                acc = ""
                for j in range(i, min(i + MAX_RUN, len(ws))):
                    acc = _key(ws[j].text) if j == i else f"{acc} {_key(ws[j].text)}"
                    if acc == want:
                        return Found(page, tuple(ws[i:j + 1]), idx)
                    if len(acc) > len(want):
                        break
            for w in ws:  # "PO:4711" printed as one word
                k = _key(w.text)
                for sep in (":", "："):
                    if sep in k and _key(k.split(sep, 1)[1]) == want and want:
                        return Found(page, (w,), idx)
        return None

    def contains_text(self, value: str) -> bool:
        """Whether the text occurs anywhere inside one row (for labels and headings, which may be part of a row)."""
        want = _key(value)
        return bool(want) and any(want in _key(r.text) for _, r in self.rows)
