"""File intake checks (§19): content type by inspection (magic bytes), size limit, SHA-256."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_BYTES = 25 * 1024 * 1024

_SIGNATURES: list[tuple[bytes, str]] = [
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
]


class IntakeError(ValueError):
    pass


@dataclass(frozen=True)
class IntakeInfo:
    path: Path
    content_type: str
    size: int
    sha256: str


def sniff(head: bytes) -> str | None:
    # PDFs may have a little junk before the header; the spec allows it within the first 1024 bytes.
    if b"%PDF-" in head[:1024]:
        return "application/pdf"
    for sig, ctype in _SIGNATURES:
        if head.startswith(sig):
            return ctype
    return None


def inspect_file(path: str | Path, max_bytes: int = DEFAULT_MAX_BYTES) -> IntakeInfo:
    p = Path(path)
    if not p.is_file():
        raise IntakeError(f"not a file: {p}")
    size = p.stat().st_size
    if size == 0:
        raise IntakeError("file is empty")
    if size > max_bytes:
        raise IntakeError(f"file is {size} bytes, limit is {max_bytes}")
    h = hashlib.sha256()
    with p.open("rb") as f:
        head = f.read(1024)
        h.update(head)
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    ctype = sniff(head)
    if ctype is None:
        raise IntakeError("unsupported content type (not PDF, PNG, JPEG or TIFF by inspection)")
    return IntakeInfo(path=p, content_type=ctype, size=size, sha256=h.hexdigest())
