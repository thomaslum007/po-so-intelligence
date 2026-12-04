"""Per-page text-layer quality (§10.1 step 1): decide whether native text is usable or OCR is needed."""

from __future__ import annotations

import re

from po_core.documents.model import TextLayer

_CID = re.compile(r"\(cid:\d+\)")

MIN_CHARS = 20
MAX_BAD_RATIO = 0.05
IMAGE_ONLY_AREA = 0.5
IMAGE_ONLY_MAX_CHARS = 50


def assess_text_layer(text: str, char_count: int, image_area_ratio: float) -> tuple[TextLayer, list[str]]:
    if char_count == 0 or not text.strip():
        reasons = ["no text characters on page"]
        if image_area_ratio > 0:
            reasons.append(f"images cover {image_area_ratio:.0%} of page")
        return TextLayer.EMPTY, reasons

    visible = [c for c in text if not c.isspace()]
    bad = text.count("�") + sum(len(m) for m in _CID.findall(text))
    bad += sum(1 for c in visible if ord(c) < 32)
    ratio = bad / max(len(visible), 1)
    if ratio > MAX_BAD_RATIO:
        return TextLayer.GARBLED, [f"{ratio:.0%} of characters are unmapped or replacement glyphs"]

    if image_area_ratio >= IMAGE_ONLY_AREA and char_count < IMAGE_ONLY_MAX_CHARS:
        return TextLayer.IMAGE_ONLY, [f"images cover {image_area_ratio:.0%} of page, only {char_count} chars"]

    if char_count < MIN_CHARS:
        return TextLayer.SPARSE, [f"only {char_count} characters"]

    return TextLayer.GOOD, []
