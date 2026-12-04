"""Phase 7 security controls in the core (§20): profile regex safety, bounded regex input, rasterisation limits.
Synthetic inputs only."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PIL import Image
from test_ocr import FakeEngine

from po_core.documents.intake import IntakeError
from po_core.documents.ocr import MAX_RENDER_PIXELS, OcrParser, render_dpi
from po_core.profiles.loader import profile_problems
from po_core.profiles.safe_regex import MAX_REGEX_INPUT, UnsafeRegex, bounded, check

FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "profiles" / "TESTCO" / "v1.json"


@pytest.mark.parametrize("pattern", [r"(a+)+$", r"(a*)*", r"(\w+\s?)+$", r"(a|aa)+", r"(ab|cd)*e", r"(\d+)-\1",
                                     r"(?P<v>a)(?P=v)", r"(?:a{1,5}){2,9}"])
def test_backtracking_prone_regexes_are_rejected(pattern):
    with pytest.raises(UnsafeRegex):
        check(pattern)


@pytest.mark.parametrize("pattern", [r"^(?P<value>\d{1,6})\s*PCS", r"[A-Z]{2,4}-\d+", r"(?P<value>[A-Z0-9-]+)$",
                                     r"(?:ab)?c+", r"(x|y)*z",
                                     r"(?P<value>M\d+(?:\.\d+)?±\d+(?:\.\d+)?g)", r"(?:a|b)c"])
def test_ordinary_regexes_are_accepted(pattern):
    assert check(pattern) == pattern


def test_profile_with_unsafe_regex_is_invalid():
    data = json.loads(FIX.read_text(encoding="utf-8"))
    data["lineTable"]["derive"] = [{"source": "productCode", "target": "colour", "regex": r"(?P<value>(\w+)+)$"}]
    probs = profile_problems(data)
    assert probs and "nested repetition" in probs[0]["message"]


def test_regex_input_is_bounded():
    assert len(bounded("x" * 10 * MAX_REGEX_INPUT)) == MAX_REGEX_INPUT
    # even an accepted pattern stays fast on a long hostile row
    import re

    t = time.perf_counter()
    re.search(check(r"(?P<value>[A-Z0-9-]+)$"), bounded("A-" * 50_000 + "!"))
    assert time.perf_counter() - t < 1


def test_huge_pdf_pages_are_rendered_coarser():
    assert render_dpi(595, 842, 300) == 300  # A4 at the configured dpi
    dpi = render_dpi(14_400, 14_400, 300)  # a 200 x 200 inch page
    assert dpi < 300 and 14_400 * 14_400 * (dpi / 72) ** 2 <= MAX_RENDER_PIXELS * 1.0001


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_image_bombs_are_refused(tmp_path):
    p = tmp_path / "bomb.png"
    Image.new("1", (9000, 9000), 1).save(p)  # 81 M pixels, a few kB on disk
    with pytest.raises((IntakeError, Image.DecompressionBombError)):
        OcrParser(FakeEngine(), deskew=False).parse(p)
