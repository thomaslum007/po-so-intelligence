"""OCR adapter tests (step 0.9). A fake engine makes them independent of any installed OCR engine; the one
real-Tesseract test is skipped when Tesseract is absent. All images are synthetic."""

from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from po_core.documents import PdfPlumberParser, TextLayer
from po_core.documents.ocr import LiteParseParser, OcrParser, OcrWord, estimate_skew, find_tesseract


class FakeEngine:
    name = "fake"
    label = "fake 0"

    def __init__(self, words=None):
        self.calls = 0
        self.sizes: list[tuple[int, int]] = []
        self.words = words if words is not None else [OcrWord("PO", 300, 150, 360, 180), OcrWord("123", 380, 150,
                                                                                                   450, 180)]

    def recognize(self, image):
        self.calls += 1
        self.sizes.append(image.size)
        return self.words


def _blank(w=2480, h=3508) -> Image.Image:
    return Image.new("L", (w, h), 255)


def test_image_words_are_converted_to_points(tmp_path):
    p = tmp_path / "scan.png"
    _blank().save(p, dpi=(300, 300))
    eng = FakeEngine()
    doc = OcrParser(eng, deskew=False).parse(p)
    page = doc.pages[0]
    assert page.width == pytest.approx(2480 * 72 / 300)  # A4 width in points
    w = page.words[0]
    assert (w.text, w.source, w.confidence) == ("PO", "ocr", None)  # uncalibrated score is not passed on
    assert w.bbox.x0 == pytest.approx(300 * 72 / 300)
    assert w.bbox.bottom == pytest.approx(180 * 72 / 300)
    assert page.text_layer == TextLayer.GOOD and "fake 0" in page.text_layer_reasons[0]


def test_implausible_image_dpi_falls_back_to_configured(tmp_path):
    p = tmp_path / "scan.png"
    _blank(1000, 1000).save(p, dpi=(5, 5))
    doc = OcrParser(FakeEngine(), dpi=200, deskew=False).parse(p)
    assert doc.pages[0].width == pytest.approx(1000 * 72 / 200)


def test_no_words_means_empty_layer(tmp_path):
    p = tmp_path / "scan.png"
    _blank(800, 800).save(p)
    page = OcrParser(FakeEngine(words=[]), deskew=False).parse(p).pages[0]
    assert page.text_layer == TextLayer.EMPTY and page.needs_ocr


def test_image_only_pdf_is_ocrd_and_native_parser_flags_it(tmp_path):
    p = tmp_path / "scan.pdf"
    _blank(1240, 1754).save(p, format="PDF", resolution=150)
    assert PdfPlumberParser().parse(p).pages[0].needs_ocr
    eng = FakeEngine()
    doc = OcrParser(eng, dpi=300, deskew=False).parse(p)
    assert eng.calls == 1
    w, h = eng.sizes[0]  # rendered at the parser's dpi, not the scan's
    assert abs(w - 2480) <= 1 and abs(h - 3508) <= 1
    assert doc.pages[0].words[0].source == "ocr"
    assert "fake 0" in doc.parser


def test_good_native_text_is_not_ocrd(tmp_path):
    pdf = tmp_path / "native.pdf"
    _native_pdf(pdf)
    eng = FakeEngine()
    doc = OcrParser(eng).parse(pdf)
    assert eng.calls == 0 and doc.pages[0].words[0].source == "nativePdf"
    forced = OcrParser(FakeEngine(), force=True, deskew=False).parse(pdf)
    assert forced.pages[0].words[0].source == "ocr"


def _native_pdf(path):
    """Minimal one-page PDF with a real text layer (hand-written, no PDF library needed)."""
    text = " ".join(f"WORD{i:03d}" for i in range(60))
    content = f"BT /F1 10 Tf 40 800 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> "
        b"/Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))


def _lined_page(angle: float) -> Image.Image:
    img = _blank(1700, 2200)
    d = ImageDraw.Draw(img)
    for y in range(200, 2000, 60):  # text-like rows of dashes
        for x in range(150, 1550, 40):
            d.rectangle([x, y, x + 28, y + 18], fill=0)
    return img.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=255)


@pytest.mark.parametrize("angle", [0.0, 0.7, -1.5, 3.0])
def test_estimate_skew(angle):
    assert estimate_skew(_lined_page(angle)) == pytest.approx(angle, abs=0.11)


def test_deskew_recorded_on_page(tmp_path):
    p = tmp_path / "skewed.png"
    _lined_page(1.2).save(p, dpi=(200, 200))
    page = OcrParser(FakeEngine()).parse(p).pages[0]
    assert page.deskew_degrees == pytest.approx(1.2, abs=0.11)
    assert any("deskewed" in r for r in page.text_layer_reasons)


def test_liteparse_backend_must_be_explicit():
    with pytest.raises(ValueError):
        LiteParseParser(ocr_backend="")


@pytest.mark.skipif(find_tesseract() is None, reason="tesseract not installed")
def test_tesseract_reads_synthetic_text(tmp_path):
    from PIL import ImageFont

    from po_core.documents.ocr import TesseractEngine

    img = _blank(1600, 400)
    ImageDraw.Draw(img).text((100, 150), "ORDER 4711 QTY 250", fill=0, font=ImageFont.load_default(size=60))
    p = tmp_path / "t.png"
    img.save(p, dpi=(300, 300))
    words = [w.text for w in OcrParser(TesseractEngine()).parse(p).pages[0].words]
    assert words == ["ORDER", "4711", "QTY", "250"]
