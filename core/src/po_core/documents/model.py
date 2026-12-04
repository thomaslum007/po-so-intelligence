"""Words, pages and documents as produced by a DocumentParserAdapter (§6.2, §10.1 step 1).

The parsing layer produces positions and text only. It never decides business meaning (§6.3).
"""

from __future__ import annotations

import unicodedata
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from po_core.models import BBox


class _D(BaseModel):
    model_config = ConfigDict(extra="forbid")


def norm_text(s: str) -> str:
    """Matching form of a string: NFKC (full-width -> ASCII, № -> No, ： -> :) and collapsed whitespace.
    Raw text is always kept separately as evidence."""
    return " ".join(unicodedata.normalize("NFKC", s).split())


class Word(_D):
    text: str  # exactly as in the source
    norm: str  # norm_text(text), used for matching
    bbox: BBox
    page: int  # 1-based
    font: str | None = None
    size: float | None = None
    source: str = "nativePdf"  # nativePdf | ocr
    confidence: float | None = None  # OCR only, and only if calibrated (§13.4)


class Rule(_D):
    """A drawn line segment (table border). Vertical: x0 == x1. Horizontal: top == bottom."""

    orientation: str  # "v" | "h"
    x0: float
    top: float
    x1: float
    bottom: float


class TextLayer(StrEnum):
    GOOD = "good"
    EMPTY = "empty"  # no text at all, probably scanned
    SPARSE = "sparse"  # a few characters only (e.g. a stamp on a scan)
    GARBLED = "garbled"  # unmapped glyphs / replacement characters
    IMAGE_ONLY = "imageOnly"  # large images and almost no text


class Page(_D):
    number: int  # 1-based
    width: float
    height: float
    rotation: int = 0
    words: list[Word] = Field(default_factory=list)
    rules: list[Rule] = Field(default_factory=list)
    char_count: int = 0
    image_area_ratio: float = 0.0
    text_layer: TextLayer
    text_layer_reasons: list[str] = Field(default_factory=list)
    # OCR pages only: the page image was rotated by -deskew_degrees before OCR, and word boxes refer to the
    # deskewed image. 0.0 for native text.
    deskew_degrees: float = 0.0

    @property
    def needs_ocr(self) -> bool:
        return self.text_layer != TextLayer.GOOD


class ParsedDocument(_D):
    sha256: str
    source_name: str
    content_type: str
    parser: str  # e.g. "pdfplumber 0.11.11"
    pages: list[Page]
