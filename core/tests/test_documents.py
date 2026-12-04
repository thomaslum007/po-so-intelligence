"""Step 0.6: document intake, text-layer quality, row clustering, pdfplumber adapter.

Synthetic data only; tests on the real benchmark PDFs are in a git-ignored ``*_local.py`` file.
"""

import pytest

from po_core.documents import IntakeError, TextLayer, Word, cluster_rows, inspect_file, norm_text
from po_core.documents.quality import assess_text_layer
from po_core.models import BBox

# --- normalization for matching ------------------------------------------------------------------

@pytest.mark.parametrize(("raw", "expected"), [
    ("Item№", "ItemNo"),
    ("ｃｔｎ", "ctn"),
    ("SHIPMENT：", "SHIPMENT:"),
    ("F・O№", "F・ONo"),
    ("  a \n b ", "a b"),
])
def test_norm_text(raw, expected):
    assert norm_text(raw) == expected


# --- intake (§19) --------------------------------------------------------------------------------

def test_intake_rejects_by_content_not_extension(tmp_path):
    fake = tmp_path / "order.pdf"
    fake.write_bytes(b"MZ\x90\x00 this is an exe")
    with pytest.raises(IntakeError, match="unsupported content type"):
        inspect_file(fake)


def test_intake_size_limit(tmp_path):
    f = tmp_path / "big.pdf"
    f.write_bytes(b"%PDF-1.7\n" + b"0" * 2000)
    with pytest.raises(IntakeError, match="limit"):
        inspect_file(f, max_bytes=1000)


def test_intake_empty(tmp_path):
    f = tmp_path / "empty.pdf"
    f.write_bytes(b"")
    with pytest.raises(IntakeError, match="empty"):
        inspect_file(f)


def test_intake_png_and_hash(tmp_path):
    f = tmp_path / "scan.bin"
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 10)
    info = inspect_file(f)
    assert info.content_type == "image/png" and len(info.sha256) == 64


# --- text-layer quality --------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "chars", "img", "expected"), [
    ("", 0, 1.0, TextLayer.EMPTY),
    ("(cid:12)(cid:13)(cid:14) ab", 30, 0.0, TextLayer.GARBLED),
    ("��� abcdefghij", 13, 0.0, TextLayer.GARBLED),
    ("APPROVED", 8, 0.95, TextLayer.IMAGE_ONLY),
    ("Page 1", 5, 0.0, TextLayer.SPARSE),
    ("PURCHASE ORDER item qty unit price amount total", 45, 0.0, TextLayer.GOOD),
])
def test_text_layer(text, chars, img, expected):
    assert assess_text_layer(text, chars, img)[0] == expected


# --- row clustering ------------------------------------------------------------------------------

def _w(text, x0, top, h=8.0):
    return Word(text=text, norm=norm_text(text), bbox=BBox(x0=x0, top=top, x1=x0 + 5 * len(text), bottom=top + h),
                page=1)


def test_cluster_rows_out_of_order_and_jitter():
    # Emitted out of order, with ~1pt jitter within a row (as in the Excel-exported POs), rows 10pt apart.
    words = [_w("blue", 274, 241.5), _w("#2038", 97, 241.5), _w("Nitrile", 128, 241.8),
             _w("S", 309, 251.1), _w("(Powder", 128, 251.9), _w("#2038", 97, 251.1)]
    rows = cluster_rows(words)
    assert [r.text for r in rows] == ["#2038 Nitrile blue", "#2038 (Powder S"]


def test_cluster_rows_empty():
    assert cluster_rows([]) == []
