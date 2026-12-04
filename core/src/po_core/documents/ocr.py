"""OCR adapters (§6.2 OCRAdapter, §10.1 step 1) for scanned pages and image files.

``OcrParser`` is a DocumentParserAdapter. It reads the native text layer first (pdfplumber) and OCRs only
the pages that need it (``Page.needs_ocr``), or every page with ``force=True``. Engines return word boxes in
image pixels. They are converted to PDF points, so the extraction layer works unchanged and keeps cell
provenance (``Word.source = "ocr"``).

Engines are optional dependencies, imported lazily. Status: **step 0.9 benchmark candidates, none adopted**
(ADR-003, docs/LICENSES.md). Engine confidences are not calibrated, so ``Word.confidence`` stays ``None``
(§13.4). The raw score is kept on ``OcrWord`` for the benchmark only.

No engine here makes a network call. docTR and RapidOCR load cached or bundled model files; Tesseract is a
local executable. ``LiteParseParser`` must be given its OCR backend explicitly, because once
OCRia-nano-1 is pulled LiteParse uses it by default and its licence does not allow production use (LICENSES.md).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from po_core.documents.intake import IntakeError, inspect_file
from po_core.documents.model import BBox, Page, ParsedDocument, TextLayer, Word, norm_text
from po_core.documents.pdf import MAX_PAGES, PdfPlumberParser

if TYPE_CHECKING:
    from PIL.Image import Image

DEFAULT_DPI = 300
# §20 (malicious files): no page is rasterised above this many pixels (A3 at 300 dpi is ~17 M).
MAX_RENDER_PIXELS = 60_000_000
OCR_TIMEOUT_S = 300


@dataclass(frozen=True)
class OcrWord:
    """One recognised word, in image pixels (origin top-left)."""

    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    score: float | None = None  # engine's own score, NOT calibrated (§13.4)


class OcrEngine(Protocol):
    name: str

    @property
    def label(self) -> str: ...  # name + version, for provenance

    def recognize(self, image: Image) -> list[OcrWord]: ...


def _pkg_version(pkg: str) -> str:
    try:
        return version(pkg)
    except PackageNotFoundError:
        return "?"


def _quad_box(quad) -> tuple[float, float, float, float]:
    xs = [float(p[0]) for p in quad]
    ys = [float(p[1]) for p in quad]
    return min(xs), min(ys), max(xs), max(ys)


# ---------------------------------------------------------------------------
# Engines
# ---------------------------------------------------------------------------


def find_tesseract() -> Path | None:
    """``PO_TESSERACT_EXE``, then PATH, then the per-user install location used on this project."""
    env = os.environ.get("PO_TESSERACT_EXE")
    if env:
        return Path(env)
    found = shutil.which("tesseract")
    if found:
        return Path(found)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        p = Path(local) / "Programs" / "Tesseract-OCR" / "tesseract.exe"
        if p.is_file():
            return p
    return None


class TesseractEngine:
    """Tesseract 5 via its executable (Apache-2.0). Word boxes from TSV output."""

    name = "tesseract"

    def __init__(self, exe: str | Path | None = None, lang: str = "eng", psm: int = 6, dpi: int = DEFAULT_DPI):
        found = Path(exe) if exe else find_tesseract()
        if found is None or not found.is_file():
            raise RuntimeError("tesseract executable not found (set PO_TESSERACT_EXE)")
        self.exe, self.lang, self.psm, self.dpi = found, lang, psm, dpi
        out = subprocess.run([str(self.exe), "--version"], capture_output=True, text=True, timeout=30)
        self._version = (out.stdout or out.stderr).split()[1] if (out.stdout or out.stderr) else "?"

    @property
    def label(self) -> str:
        return f"tesseract {self._version} psm{self.psm} {self.lang}"

    def recognize(self, image: Image) -> list[OcrWord]:
        buf = BytesIO()
        image.convert("L").save(buf, format="PNG")
        p = subprocess.run(
            [str(self.exe), "stdin", "stdout", "-l", self.lang, "--psm", str(self.psm), "--dpi", str(self.dpi), "tsv"],
            input=buf.getvalue(), capture_output=True, timeout=OCR_TIMEOUT_S, check=True,
        )
        words: list[OcrWord] = []
        for line in p.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
            f = line.split("\t")
            if len(f) != 12 or f[0] != "5" or not f[11].strip():
                continue
            left, top, w, h = (float(v) for v in f[6:10])
            conf = float(f[10])
            words.append(OcrWord(f[11].strip(), left, top, left + w, top + h, conf / 100 if conf >= 0 else None))
        return words


class RapidOcrEngine:
    """RapidOCR (Apache-2.0): PaddleOCR PP-OCR models on ONNX Runtime. Word boxes via ``return_word_box``."""

    name = "rapidocr"

    def __init__(self):
        from rapidocr import RapidOCR

        self._ocr = RapidOCR()

    @property
    def label(self) -> str:
        return f"rapidocr {_pkg_version('rapidocr')}"

    def recognize(self, image: Image) -> list[OcrWord]:
        r = self._ocr(image.convert("RGB"), return_word_box=True)
        if r.txts is None:
            return []
        words: list[OcrWord] = []
        word_results = r.word_results or ()
        for i, (txt, score, quad) in enumerate(zip(r.txts, r.scores, r.boxes, strict=True)):
            parts = word_results[i] if i < len(word_results) else ()
            if parts:
                for wt, ws, wq in parts:
                    if wt.strip():
                        words.append(OcrWord(wt.strip(), *_quad_box(wq), float(ws)))
            elif txt.strip():  # no word split available: keep the segment, flagged by its length
                words.append(OcrWord(txt.strip(), *_quad_box(quad), float(score)))
        return words


class DoctrEngine:
    """docTR (Apache-2.0) on PyTorch CPU. Weights must already be cached (~/.cache/doctr)."""

    name = "doctr"

    def __init__(self, det_arch: str = "fast_base", reco_arch: str = "crnn_vgg16_bn"):
        from doctr.models import ocr_predictor

        self.det_arch, self.reco_arch = det_arch, reco_arch
        self._model = ocr_predictor(det_arch=det_arch, reco_arch=reco_arch, pretrained=True)

    @property
    def label(self) -> str:
        return f"doctr {_pkg_version('python-doctr')} {self.det_arch}+{self.reco_arch}"

    def recognize(self, image: Image) -> list[OcrWord]:
        import numpy as np

        rgb = image.convert("RGB")
        w, h = rgb.size
        exp = self._model([np.asarray(rgb)]).export()
        words: list[OcrWord] = []
        for page in exp["pages"]:
            for block in page["blocks"]:
                for line in block["lines"]:
                    for wd in line["words"]:
                        (x0, y0), (x1, y1) = wd["geometry"]
                        if wd["value"].strip():
                            words.append(OcrWord(wd["value"].strip(), x0 * w, y0 * h, x1 * w, y1 * h,
                                                 float(wd["confidence"])))
        return words


ENGINES = {"tesseract": TesseractEngine, "rapidocr": RapidOcrEngine, "doctr": DoctrEngine}


def make_engine(name: str, **kw) -> OcrEngine:
    if name not in ENGINES:
        raise ValueError(f"unknown OCR engine {name!r}; choose from {sorted(ENGINES)}")
    return ENGINES[name](**kw)


# ---------------------------------------------------------------------------
# Parser adapters
# ---------------------------------------------------------------------------


def _to_words(ocr: list[OcrWord], page_no: int, px_to_pt: float) -> list[Word]:
    return [
        Word(text=w.text, norm=norm_text(w.text), page=page_no, source="ocr",
             bbox=BBox(x0=w.x0 * px_to_pt, top=w.top * px_to_pt, x1=w.x1 * px_to_pt, bottom=w.bottom * px_to_pt))
        for w in ocr
        if norm_text(w.text)
    ]


MAX_SKEW = 5.0  # degrees searched either way
MIN_SKEW = 0.1  # smaller estimates are left alone


def estimate_skew(image: Image, max_angle: float = MAX_SKEW) -> float:
    """Counter-clockwise skew of the text lines in degrees, by projection profile: the angle whose
    de-rotation gives the sharpest row profile. Deterministic. Works on a downsampled copy."""
    import numpy as np
    from PIL import Image as PILImage

    g = image.convert("L")
    scale = min(1.0, 1600 / max(g.size))
    if scale < 1.0:
        g = g.resize((max(1, round(g.width * scale)), max(1, round(g.height * scale))),
                     PILImage.Resampling.BILINEAR)
    a = np.asarray(g, dtype=np.int16)
    ink = PILImage.fromarray(((a < int(np.median(a)) - 40) * 255).astype(np.uint8), mode="L")

    def sharpness(angle: float) -> float:
        rows = np.asarray(ink.rotate(-angle, resample=PILImage.Resampling.NEAREST), dtype=np.float64).sum(axis=1)
        return float(np.square(np.diff(rows)).sum())

    def search(lo: float, hi: float, step: float) -> float:
        n = round((hi - lo) / step)
        return max((lo + i * step for i in range(n + 1)), key=sharpness)

    coarse = search(-max_angle, max_angle, 0.25)
    return round(search(coarse - 0.25, coarse + 0.25, 0.05), 2)


def deskew(image: Image) -> tuple[Image, float]:
    from PIL import Image as PILImage

    angle = estimate_skew(image)
    if abs(angle) < MIN_SKEW:
        return image, 0.0
    white = 255 if image.mode in ("L", "1") else (255,) * len(image.getbands())
    return image.rotate(-angle, resample=PILImage.Resampling.BICUBIC, fillcolor=white), angle


def _ocr_page(engine: OcrEngine, image: Image, number: int, dpi: float, rules=None, rotation: int = 0,
              do_deskew: bool = True) -> Page:
    px_to_pt = 72.0 / dpi
    angle = 0.0
    if do_deskew:
        image, angle = deskew(image)
    words = _to_words(engine.recognize(image), number, px_to_pt)
    reasons = [f"text from OCR ({engine.label}, {dpi:g} dpi)" if words else "OCR found no text"]
    if angle:
        reasons.append(f"deskewed by {angle:+.2f} degrees before OCR")
        rules = []  # vector rules from the PDF no longer line up with the deskewed image
    return Page(
        number=number, width=image.width * px_to_pt, height=image.height * px_to_pt, rotation=rotation,
        words=words, rules=list(rules or []), char_count=sum(len(w.text) for w in words), image_area_ratio=1.0,
        text_layer=TextLayer.GOOD if words else TextLayer.EMPTY, text_layer_reasons=reasons,
        deskew_degrees=angle,
    )


def render_dpi(width_pt: float, height_pt: float, dpi: float) -> float:
    """The configured dpi, or less if the page would exceed ``MAX_RENDER_PIXELS``."""
    px = width_pt * height_pt * (dpi / 72) ** 2
    return dpi if px <= MAX_RENDER_PIXELS else dpi * (MAX_RENDER_PIXELS / px) ** 0.5


class OcrParser:
    """Native text where it is good, OCR where it is not (or everywhere with ``force``)."""

    def __init__(self, engine: OcrEngine, dpi: int = DEFAULT_DPI, force: bool = False, max_pages: int = MAX_PAGES,
                 deskew: bool = True):
        self.engine, self.dpi, self.force, self.max_pages, self.deskew = engine, dpi, force, max_pages, deskew
        self.name = f"ocr:{engine.name}"

    def parse(self, path: str | Path) -> ParsedDocument:
        info = inspect_file(path)
        if info.content_type == "application/pdf":
            return self._parse_pdf(info)
        return self._parse_image(info)

    def _parse_pdf(self, info) -> ParsedDocument:
        import pypdfium2 as pdfium

        native = PdfPlumberParser(max_pages=self.max_pages).parse(info.path)
        todo = [p.number for p in native.pages if self.force or p.needs_ocr]
        if not todo:
            return native
        pages = list(native.pages)
        pdf = pdfium.PdfDocument(str(info.path))
        try:
            for n in todo:
                old = pages[n - 1]
                dpi = render_dpi(*pdf[n - 1].get_size(), self.dpi)  # a huge page size is rendered coarser
                image = pdf[n - 1].render(scale=dpi / 72).to_pil()
                pages[n - 1] = _ocr_page(self.engine, image, n, dpi, old.rules, old.rotation, self.deskew)
        finally:
            pdf.close()
        return native.model_copy(update={"pages": pages, "parser": f"{native.parser} + {self.engine.label}"})

    def _parse_image(self, info) -> ParsedDocument:
        from PIL import Image, ImageSequence

        pages: list[Page] = []
        Image.MAX_IMAGE_PIXELS = MAX_RENDER_PIXELS  # larger images raise instead of only warning (decompression bombs)
        with Image.open(info.path) as im:
            for n, frame in enumerate(ImageSequence.Iterator(im), start=1):
                if n > self.max_pages:
                    raise IntakeError(f"more than {self.max_pages} pages")
                if frame.size[0] * frame.size[1] > MAX_RENDER_PIXELS:
                    raise IntakeError(f"page {n} is larger than {MAX_RENDER_PIXELS:,} pixels")
                dpi_info = frame.info.get("dpi")
                # Image resolution is only trusted in a sane range; otherwise the configured dpi is used.
                # PNG stores pixels per metre, so 300 dpi reads back as 299.9994: round to whole dpi.
                dpi = float(self.dpi)
                if dpi_info and 70 <= float(dpi_info[0]) <= 1200:
                    dpi = float(round(float(dpi_info[0])))
                pages.append(_ocr_page(self.engine, frame.copy(), n, dpi, do_deskew=self.deskew))
        return ParsedDocument(sha256=info.sha256, source_name=info.path.name, content_type=info.content_type,
                              parser=self.engine.label, pages=pages)


class LiteParseParser:
    """LiteParse (Apache-2.0) with word boxes. ``ocr_backend`` is required: "tesseract" or "ocria-nano"
    (OCRia-nano-1 is benchmark-only, see LICENSES.md). PDFs only; coordinates are scaled to PDF points."""

    def __init__(self, ocr_backend: str, dpi: int = DEFAULT_DPI):
        if not ocr_backend:
            raise ValueError("ocr_backend must be set explicitly")
        self.ocr_backend, self.dpi = ocr_backend, dpi
        self.name = f"liteparse:{ocr_backend}"

    @property
    def label(self) -> str:
        return f"liteparse {_pkg_version('liteparse')} ocr={self.ocr_backend}"

    def parse(self, path: str | Path) -> ParsedDocument:
        import pypdfium2 as pdfium
        from liteparse import LiteParse

        info = inspect_file(path)
        if info.content_type != "application/pdf":
            raise IntakeError("LiteParseParser accepts PDFs only")
        pdf = pdfium.PdfDocument(str(info.path))
        try:
            sizes = [pdf[i].get_size() for i in range(len(pdf))]
        finally:
            pdf.close()
        if len(sizes) > MAX_PAGES:
            raise IntakeError(f"{len(sizes)} pages exceeds limit of {MAX_PAGES}")
        res = LiteParse(ocr_enabled=True, ocr_backend=self.ocr_backend, emit_word_boxes=True, dpi=self.dpi,
                        quiet=True).parse(str(info.path))
        pages: list[Page] = []
        for i, lp in enumerate(res.pages):
            n = i + 1
            w_pt, h_pt = sizes[i]
            sx, sy = w_pt / float(lp.width), h_pt / float(lp.height)
            words: list[Word] = []
            for item in lp.text_items or []:
                source = "ocr" if item.font_name == "OCR" else "nativePdf"  # LiteParse marks OCR text this way
                for wb in item.words or []:
                    if norm_text(wb.text):
                        words.append(Word(
                            text=wb.text, norm=norm_text(wb.text), page=n, source=source,
                            bbox=BBox(x0=wb.x * sx, top=wb.y * sy, x1=(wb.x + wb.width) * sx,
                                      bottom=(wb.y + wb.height) * sy)))
            pages.append(Page(
                number=n, width=w_pt, height=h_pt, words=words, char_count=sum(len(w.text) for w in words),
                image_area_ratio=1.0, text_layer=TextLayer.GOOD if words else TextLayer.EMPTY,
                text_layer_reasons=[f"text from {self.label}"]))
        return ParsedDocument(sha256=info.sha256, source_name=info.path.name, content_type=info.content_type,
                              parser=self.label, pages=pages)
