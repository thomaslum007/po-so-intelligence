"""Shared helpers for the step 0.9 benchmarks (DEVELOPMENT_PLAN §0.9, ADR-003).

Inputs come from the git-ignored ``corpus/`` (a PDF next to its ``.truth.json``). Every output (synthetic
scans, raw results) goes to ``corpus/_bench/``, which is also git-ignored, because it contains customer
content. Reports for ``docs/`` must contain aggregate numbers and document ids such as "CMED-1" only.
"""

from __future__ import annotations

import math
import os
import socket
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORPUS = REPO / "corpus"
OUT = CORPUS / "_bench"
PROFILES = REPO / "profiles"


@dataclass(frozen=True)
class Doc:
    id: str  # e.g. "CMED-1": safe to print in committed reports
    customer: str
    pdf: Path
    truth: Path
    profile: Path


def corpus_docs() -> list[Doc]:
    from po_core.scoring import TRUTH_SUFFIX, load_truth

    docs: list[Doc] = []
    for folder in sorted(p for p in CORPUS.iterdir() if p.is_dir() and not p.name.startswith("_")):
        for i, tp in enumerate(sorted(folder.glob(f"*{TRUTH_SUFFIX}")), start=1):
            t = load_truth(tp)
            pdf = tp.with_name(t.document)
            prof = PROFILES / t.customer / "v1.json"
            if pdf.exists() and prof.exists():
                docs.append(Doc(f"{t.customer}-{i}", t.customer, pdf, tp, prof))
    return docs


# ---------------------------------------------------------------------------
# Synthetic scans
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScanPreset:
    """A deterministic imitation of a scanner/fax. Not a substitute for real scans."""

    name: str
    dpi: int
    blur: float = 0.0  # Gaussian radius in pixels
    noise: float = 0.0  # Gaussian sigma, grey levels
    ink: int = 0  # darkest grey after contrast loss (0 = black ink)
    paper: int = 255  # paper grey
    jpeg: int | None = None  # JPEG quality for a lossy round trip
    angle: float = 0.0  # degrees, counter-clockwise


PRESETS = {
    p.name: p
    for p in [
        ScanPreset("clean300", dpi=300),
        ScanPreset("office200", dpi=200, blur=0.6, noise=10, ink=35, paper=242, jpeg=70),
        ScanPreset("skew200", dpi=200, blur=0.6, noise=10, ink=35, paper=242, jpeg=70, angle=1.0),
        ScanPreset("poor150", dpi=150, blur=0.9, noise=18, ink=60, paper=230, jpeg=45, angle=0.4),
    ]
}


def make_scan(pdf: Path, preset: ScanPreset, out: Path, seed: int = 9) -> Path:
    """Render every page, degrade it and save an image-only PDF with the same page size in points."""
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    out.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    images: list[Image.Image] = []
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for page in doc:
            img = page.render(scale=preset.dpi / 72, grayscale=True).to_pil().convert("L")
            if preset.blur:
                img = img.filter(ImageFilter.GaussianBlur(preset.blur))
            if preset.angle:
                img = img.rotate(preset.angle, resample=Image.Resampling.BICUBIC, fillcolor=255)
            a = np.asarray(img, dtype=np.float64)
            a = preset.ink + a * (preset.paper - preset.ink) / 255.0
            if preset.noise:
                a = a + rng.normal(0, preset.noise, a.shape)
            img = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), mode="L")
            if preset.jpeg:
                from io import BytesIO

                buf = BytesIO()
                img.save(buf, format="JPEG", quality=preset.jpeg)
                img = Image.open(BytesIO(buf.getvalue())).convert("L")
            images.append(img)
    finally:
        doc.close()
    images[0].save(out, format="PDF", resolution=preset.dpi, save_all=True, append_images=images[1:])
    return out


def scan_point(x: float, y: float, page_w: float, page_h: float, angle: float) -> tuple[float, float]:
    """Where a point of the original page (PDF points) lands on a copy rotated by ``angle`` degrees
    counter-clockwise about the page centre (the scan, minus any deskew the parser applied)."""
    if abs(angle) < 1e-9:
        return x, y
    th = math.radians(angle)
    cx, cy = page_w / 2, page_h / 2
    dx, dy = x - cx, y - cy
    return cx + dx * math.cos(th) + dy * math.sin(th), cy - dx * math.sin(th) + dy * math.cos(th)


# ---------------------------------------------------------------------------
# Offline guard and memory
# ---------------------------------------------------------------------------

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
BLOCKED: list[str] = []


def install_network_guard() -> None:
    """Best-effort offline check *inside this Python process*: any non-loopback socket connect raises and
    is recorded. HTTP clients in native code that honour proxy variables are pointed at a dead local port.
    This does NOT cover child processes that ignore proxies; a true test needs the network disabled."""
    for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE"):
        os.environ[k] = "1"
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ[k] = "http://127.0.0.1:9"
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost,::1"

    orig_connect, orig_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def _check(addr) -> None:
        host = addr[0] if isinstance(addr, tuple) else str(addr)
        if host not in _LOOPBACK:
            BLOCKED.append(str(addr))
            raise OSError(f"network blocked by benchmark guard: {addr}")

    def connect(self, addr):
        _check(addr)
        return orig_connect(self, addr)

    def connect_ex(self, addr):
        _check(addr)
        return orig_connect_ex(self, addr)

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]


def peak_rss_mb() -> float | None:
    """Peak working set of this process (Windows). Child processes (tesseract.exe, java) are not included."""
    try:
        import psutil

        mi = psutil.Process().memory_info()
        return round(getattr(mi, "peak_wset", mi.rss) / 2**20)
    except Exception:
        return None
