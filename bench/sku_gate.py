"""Does the OCR SKU gate (policy ``ocrSkuMaster``) catch OCR misreads? (Step 0.9 finding B3.)

Runs RapidOCR on the synthetic scans and scores each order three ways:
- ``no master``: no master data (as in ``ocr_bench.py``),
- ``master``: a *stand-in* product master holding exactly the SKUs the native-text pipeline extracts from the
  same PO (native extraction scores 100% on the draft truth). This simulates a complete, correct master.
  It is optimistic: a real master also holds other SKUs, so a misread could match a real but wrong SKU.

    python bench/sku_gate.py [--presets office200,skew200,poor150] [--docs CMED-1,...]

Writes ``corpus/_bench/sku_gate.md`` (git-ignored; document ids only).
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUT, corpus_docs, install_network_guard


def _master_from(order):
    from po_core.uom import MasterData, UomDef, UomRegistry, Variant

    reg = UomRegistry(uoms={"PCS": UomDef(code="PCS", category="count")})
    variants = {ln.sku_key: Variant(product_code=str(ln.value("productCode")), sku_key=ln.sku_key)
                for ln in order.lines if ln.sku_key}
    return MasterData(version="bench-standin", registry=reg, variants=variants)


def main() -> int:
    install_network_guard()
    from common import BLOCKED
    from ocr_bench import scan_path

    from po_core import issue_codes as ic
    from po_core.documents import PdfPlumberParser
    from po_core.documents.ocr import OcrParser, make_engine
    from po_core.pipeline import process
    from po_core.profiles.loader import load_profile
    from po_core.scoring import load_truth, score

    ap = argparse.ArgumentParser()
    ap.add_argument("--presets", default="office200,skew200,poor150")
    ap.add_argument("--docs", default="")
    a = ap.parse_args()
    ids = [d for d in a.docs.split(",") if d]

    parser = OcrParser(make_engine("rapidocr"), force=True)
    rows = []
    for doc in corpus_docs():
        if ids and doc.id not in ids:
            continue
        profile, truth = load_profile(doc.profile), load_truth(doc.truth)
        master = _master_from(process(doc.pdf, profile, None, parser=PdfPlumberParser(), test_mode=True))
        for preset in a.presets.split(","):
            t0 = time.perf_counter()
            parsed = parser.parse(scan_path(doc, preset))
            secs = time.perf_counter() - t0

            class _Fixed:
                def parse(self, _src, _p=parsed):
                    return _p

            for mode, m in (("no master", None), ("master", master)):
                order = process(doc.pdf, profile, m, parser=_Fixed(), test_mode=True)
                s = score(order, truth)
                gate = [i for i in order.issues if i.code == ic.OCR_SKU_NOT_VERIFIED]
                rows.append({
                    "doc": doc.id, "preset": preset, "mode": mode, "ocr_s": round(secs, 1),
                    "lines_ok": f"{s.lines_all_correct}/{s.truth_lines}",
                    "wrong_fields": sum(1 for f in s.fields if f.correct is False),
                    "silent_errors": len(s.silent_errors),
                    "gate_issues": len(gate),
                    "gate_lines": sorted({i.line_no for i in gate if i.line_no is not None}),
                })
                print(rows[-1], flush=True)
    cols = list(rows[0])
    md = ["# OCR SKU gate (RapidOCR, stand-in master; draft truth)", "", f"Network attempts blocked: {len(BLOCKED)}",
          "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    md += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in rows]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sku_gate.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
