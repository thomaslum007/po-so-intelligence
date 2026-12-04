"""Logging: rotating file under ``data/logs`` plus stderr. Messages carry ids, hashes and counts only, never
document text (§20)."""

from __future__ import annotations

import logging
import logging.handlers

from po_server.settings import Settings

# Libraries that read document content log it at DEBUG (pdfminer logs every text token): never below WARNING.
DOCUMENT_LIBRARIES = ("pdfminer", "pdfplumber", "PIL", "rapidocr", "onnxruntime", "doctr", "pypdfium2", "openpyxl")


def quiet_document_libraries() -> None:
    for name in DOCUMENT_LIBRARIES:
        logging.getLogger(name).setLevel(logging.WARNING)


def setup_logging(settings: Settings, name: str, level: int = logging.INFO) -> None:
    quiet_document_libraries()
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("po_server")
    if root.handlers:
        return
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(process)d] %(message)s")
    fh = logging.handlers.RotatingFileHandler(settings.log_dir / f"{name}.log", maxBytes=5_000_000, backupCount=5,
                                              encoding="utf-8")
    sh = logging.StreamHandler()
    for h in (fh, sh):
        h.setFormatter(fmt)
        root.addHandler(h)
