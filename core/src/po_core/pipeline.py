"""End-to-end deterministic pipeline (§6.1): file -> words -> extraction -> normalization ->
conversion -> validation. No LLM call anywhere in this path."""

from __future__ import annotations

from pathlib import Path

from po_core.assemble import assemble, converter_for
from po_core.documents.pdf import DocumentParserAdapter, PdfPlumberParser
from po_core.extraction import extract
from po_core.models import Order, RawOrder
from po_core.profiles.model import Profile
from po_core.review import Corrections
from po_core.uom.masterdata import MasterData
from po_core.validation import ValidationContext, validate


def process(
    path: str | Path,
    profile: Profile,
    master: MasterData | None = None,
    *,
    parser: DocumentParserAdapter | None = None,
    test_mode: bool = False,
    existing_po_numbers: frozenset[str] = frozenset(),
    existing_hashes: frozenset[str] = frozenset(),
) -> Order:
    return process_with_raw(path, profile, master, parser=parser, test_mode=test_mode,
                            existing_po_numbers=existing_po_numbers, existing_hashes=existing_hashes)[1]


def process_with_raw(
    path: str | Path,
    profile: Profile,
    master: MasterData | None = None,
    *,
    parser: DocumentParserAdapter | None = None,
    test_mode: bool = False,
    existing_po_numbers: frozenset[str] = frozenset(),
    existing_hashes: frozenset[str] = frozenset(),
) -> tuple[RawOrder, Order]:
    """Like ``process`` but also returns the raw extraction, which review corrections are applied to."""
    doc = (parser or PdfPlumberParser()).parse(path)
    raw = extract(doc, profile)
    return raw, rebuild(raw, profile, master, test_mode=test_mode, existing_po_numbers=existing_po_numbers,
                        existing_hashes=existing_hashes)


def rebuild(
    raw: RawOrder,
    profile: Profile,
    master: MasterData | None = None,
    corrections: Corrections | None = None,
    *,
    test_mode: bool = False,
    existing_po_numbers: frozenset[str] = frozenset(),
    existing_hashes: frozenset[str] = frozenset(),
) -> Order:
    """Raw extraction (+ reviewer corrections) -> normalized, converted, validated order. No document parsing."""
    conv = converter_for(profile, master)
    order = assemble(raw, profile, conv, corrections)
    ctx = ValidationContext(profile=profile, master=master, converter=conv, test_mode=test_mode,
                            existing_po_numbers=existing_po_numbers, existing_hashes=existing_hashes)
    order.issues = validate(order, ctx)
    return order
