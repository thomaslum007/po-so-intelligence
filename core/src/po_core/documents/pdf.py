"""Native PDF text layer via pdfplumber (MIT). Implements DocumentParserAdapter.

PyMuPDF is deliberately not used (AGPL, §5).
"""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path
from typing import Protocol

from po_core.documents.intake import IntakeError, inspect_file
from po_core.documents.model import BBox, Page, ParsedDocument, Rule, Word, norm_text
from po_core.documents.quality import assess_text_layer

MAX_PAGES = 200


class DocumentParserAdapter(Protocol):
    name: str

    def parse(self, path: str | Path) -> ParsedDocument: ...


def _rules(page) -> list[Rule]:
    """Table borders from drawn lines and rectangle edges, de-duplicated to 0.5pt."""
    seen: set[tuple] = set()
    out: list[Rule] = []
    for e in page.edges:
        o = e.get("orientation")
        if o not in ("v", "h"):
            continue
        key = (o, round(e["x0"] * 2), round(e["top"] * 2), round(e["x1"] * 2), round(e["bottom"] * 2))
        if key in seen:
            continue
        seen.add(key)
        out.append(Rule(orientation=o, x0=e["x0"], top=e["top"], x1=e["x1"], bottom=e["bottom"]))
    return out


def _image_area_ratio(page) -> float:
    area = float(page.width * page.height) or 1.0
    covered = 0.0
    for im in page.images:
        w = max(0.0, min(im["x1"], page.width) - max(im["x0"], 0))
        h = max(0.0, min(im["bottom"], page.height) - max(im["top"], 0))
        covered += w * h
    return min(1.0, covered / area)


class PdfPlumberParser:
    name = "pdfplumber"

    def __init__(self, max_pages: int = MAX_PAGES):
        self.max_pages = max_pages

    def parse(self, path: str | Path) -> ParsedDocument:
        import pdfplumber  # optional dependency: core[pdf]

        info = inspect_file(path)
        if info.content_type != "application/pdf":
            raise IntakeError(f"{info.content_type} is not a PDF; route images to the OCR adapter")

        pages: list[Page] = []
        with pdfplumber.open(info.path) as pdf:
            if len(pdf.pages) > self.max_pages:
                raise IntakeError(f"{len(pdf.pages)} pages exceeds limit of {self.max_pages}")
            for n, p in enumerate(pdf.pages, start=1):
                # extra_attrs splits words at font/size changes: separates glued labels such as
                # "SHIPMENT：" + "ETD" that are drawn in different fonts.
                raw_words = p.extract_words(extra_attrs=["fontname", "size"])
                words = [
                    Word(
                        text=w["text"],
                        norm=norm_text(w["text"]),
                        bbox=BBox(x0=w["x0"], top=w["top"], x1=w["x1"], bottom=w["bottom"]),
                        page=n,
                        font=w.get("fontname"),
                        size=w.get("size"),
                    )
                    for w in raw_words
                ]
                text = " ".join(w.text for w in words)
                img = _image_area_ratio(p)
                quality, reasons = assess_text_layer(text, len(p.chars), img)
                pages.append(Page(
                    number=n, width=float(p.width), height=float(p.height), rotation=int(p.rotation or 0),
                    words=words, rules=_rules(p), char_count=len(p.chars), image_area_ratio=img,
                    text_layer=quality, text_layer_reasons=reasons,
                ))

        return ParsedDocument(sha256=info.sha256, source_name=info.path.name, content_type=info.content_type,
                              parser=f"pdfplumber {version('pdfplumber')}", pages=pages)
