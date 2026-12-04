"""Step 0.9 OCR benchmark: each engine reads synthetic scans of the corpus POs through the full deterministic
pipeline, and the result is scored against the ``.truth.json`` files.

    python bench/ocr_bench.py                       # all engines, all presets
    python bench/ocr_bench.py --engines rapidocr,tesseract-psm6 --presets office200

Each engine runs in its own child process (clean peak-RAM figure, network guard installed before any engine
import). Raw results: ``corpus/_bench/ocr/<engine>.json``; summary: ``corpus/_bench/ocr_summary.md``.
Both are git-ignored. The summary uses document ids only.

Metrics per engine x preset x document:
- word accuracy: native-PDF words whose position on the scan is covered by an OCR word with identical text
- token recall: native tokens of >= 3 characters found anywhere in the OCR output
- header / line-field accuracy, missed and extra lines, **silent errors** (wrong, no issue raised), blocking
  issues: the same scorer as step 0.8
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUT, PRESETS, Doc, corpus_docs, install_network_guard, make_scan, peak_rss_mb, scan_point

ENGINES: dict[str, tuple[str, dict]] = {
    "native": ("native", {}),  # baseline: pdfplumber on the original PDF (presets ignored)
    "tesseract-psm6": ("tesseract", {"psm": 6}),
    "tesseract-psm11": ("tesseract", {"psm": 11}),
    "tesseract-psm11-jpn": ("tesseract", {"psm": 11, "lang": "eng+jpn"}),
    "rapidocr": ("rapidocr", {}),
    "doctr": ("doctr", {}),
    "liteparse-tesseract": ("liteparse", {"ocr_backend": "tesseract"}),
    "liteparse-ocria": ("liteparse", {"ocr_backend": "ocria-nano"}),  # licence: benchmark only
}


def scan_path(doc: Doc, preset: str) -> Path:
    return OUT / "scans" / preset / f"{doc.id}.pdf"


# ---------------------------------------------------------------------------
# Worker (child process)
# ---------------------------------------------------------------------------


class _Fixed:
    """A parser that returns an already-parsed document (so OCR time is measured on its own)."""

    def __init__(self, doc):
        self.doc, self.name = doc, "fixed"

    def parse(self, path):
        return self.doc


def _word_metrics(ref_doc, ocr_doc, preset) -> dict:
    hits = total = 0
    for rp, op in zip(ref_doc.pages, ocr_doc.pages, strict=False):
        for w in rp.words:
            total += 1
            cx, cy = scan_point((w.bbox.x0 + w.bbox.x1) / 2, (w.bbox.top + w.bbox.bottom) / 2,
                                rp.width, rp.height, preset.angle - op.deskew_degrees)
            if any(o.norm == w.norm and o.bbox.x0 - 1.5 <= cx <= o.bbox.x1 + 1.5
                   and o.bbox.top - 1.5 <= cy <= o.bbox.bottom + 1.5 for o in op.words):
                hits += 1
    ref = {w.norm for p in ref_doc.pages for w in p.words if len(w.norm) >= 3}
    got = {t for p in ocr_doc.pages for w in p.words for t in w.norm.split()}
    return {"word_hits": hits, "word_total": total, "token_hits": len(ref & got), "token_total": len(ref),
            "ocr_words": sum(len(p.words) for p in ocr_doc.pages),
            "deskew": [p.deskew_degrees for p in ocr_doc.pages]}


def _make_parser(kind: str, kw: dict):
    from po_core.documents import PdfPlumberParser
    from po_core.documents.ocr import LiteParseParser, OcrParser, make_engine

    if kind == "native":
        return PdfPlumberParser(), "pdfplumber"
    if kind == "liteparse":
        p = LiteParseParser(**kw)
        return p, p.label
    eng = make_engine(kind, **kw)
    return OcrParser(eng, force=True), eng.label


def worker(engine: str, presets: list[str], doc_ids: list[str] | None) -> dict:
    install_network_guard()
    from common import BLOCKED

    from po_core.documents import PdfPlumberParser
    from po_core.pipeline import process
    from po_core.profiles.loader import load_profile
    from po_core.scoring import load_truth, score

    kind, kw = ENGINES[engine]
    res: dict = {"engine": engine, "runs": []}
    t0 = time.perf_counter()
    try:
        parser, label = _make_parser(kind, kw)
    except Exception as e:
        res.update(error=f"{type(e).__name__}: {e}", blocked=BLOCKED)
        return res
    res.update(label=label, init_s=round(time.perf_counter() - t0, 2))

    native = PdfPlumberParser()
    for doc in corpus_docs():
        if doc_ids and doc.id not in doc_ids:
            continue
        ref = native.parse(doc.pdf)
        profile, truth = load_profile(doc.profile), load_truth(doc.truth)
        for preset in ["native"] if kind == "native" else presets:
            run = {"doc": doc.id, "preset": preset}
            try:
                src = doc.pdf if kind == "native" else scan_path(doc, preset)
                t1 = time.perf_counter()
                parsed = parser.parse(src)
                run["ocr_s"] = round(time.perf_counter() - t1, 2)
                run.update(_word_metrics(ref, parsed, PRESETS.get(preset, PRESETS["clean300"])))
                order = process(src, profile, None, parser=_Fixed(parsed), test_mode=True)
                s = score(order, truth)
                run.update(
                    header=list(s.header_acc), line_fields=list(s.line_field_acc), truth_lines=s.truth_lines,
                    extracted_lines=s.extracted_lines, lines_all_correct=s.lines_all_correct,
                    missed_lines=len(s.missed_lines), extra_lines=len(s.extra_lines),
                    silent_errors=len(s.silent_errors), blocking=s.blocking_issues,
                    issue_codes=sorted({str(i.code) for i in order.issues}),
                )
            except Exception as e:
                run.update(error=f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-800:])
            res["runs"].append(run)
            print(f"  {engine} {doc.id} {preset}: {run.get('ocr_s', '-')}s "
                  f"lines {run.get('lines_all_correct', '-')}/{run.get('truth_lines', '-')} "
                  f"silent {run.get('silent_errors', '-')} {run.get('error', '')}", flush=True)
    res.update(peak_rss_mb=peak_rss_mb(), blocked=BLOCKED)
    return res


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def _pct(a: int, b: int) -> str:
    return "n/a" if not b else f"{100 * a / b:.1f}%"


def summarize(results: list[dict]) -> str:
    out = ["# OCR benchmark summary (synthetic scans, draft truth)", "",
           "Draft truth only: not an accuracy claim. Silent errors = wrong values with no issue raised.", "",
           "| Engine | Preset | Word acc | Token recall | Header | Line fields | Lines all correct | Missed/extra "
           "lines | Silent errors | Blocking issues | OCR s/page (mean) |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        if "error" in r:
            out.append(f"| {r['engine']} | — | failed: {r['error']} |||||||||")
            continue
        for preset in dict.fromkeys(x["preset"] for x in r["runs"]):
            runs = [x for x in r["runs"] if x["preset"] == preset and "error" not in x]
            errs = [x for x in r["runs"] if x["preset"] == preset and "error" in x]

            def tot(k, i=None, runs=runs):
                return sum((x[k][i] if i is not None else x[k]) for x in runs)

            secs = [x["ocr_s"] for x in runs]
            out.append(
                f"| {r['engine']} | {preset} | {_pct(tot('word_hits'), tot('word_total'))} | "
                f"{_pct(tot('token_hits'), tot('token_total'))} | {_pct(tot('header', 0), tot('header', 1))} | "
                f"{_pct(tot('line_fields', 0), tot('line_fields', 1))} | "
                f"{tot('lines_all_correct')}/{tot('truth_lines')} | {tot('missed_lines')}/{tot('extra_lines')} | "
                f"{tot('silent_errors')} | {tot('blocking')} | "
                f"{(sum(secs) / len(secs)) if secs else 0:.1f}{f' ({len(errs)} failed)' if errs else ''} |")
    out += ["", "| Engine | Version | Model load s | Peak RAM MB (this process) | Blocked network attempts |",
            "|---|---|---|---|---|"]
    for r in results:
        out.append(f"| {r['engine']} | {r.get('label', '—')} | {r.get('init_s', '—')} | {r.get('peak_rss_mb', '—')} | "
                   f"{len(r.get('blocked', []))} |")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", default=",".join(ENGINES))
    ap.add_argument("--presets", default=",".join(PRESETS))
    ap.add_argument("--docs", default="")
    ap.add_argument("--worker", default="")
    ap.add_argument("--summary-only", action="store_true", help="rebuild the summary from saved results")
    a = ap.parse_args()
    presets = [p for p in a.presets.split(",") if p]
    doc_ids = [d for d in a.docs.split(",") if d] or None

    if a.worker:
        res = worker(a.worker, presets, doc_ids)
        (OUT / "ocr").mkdir(parents=True, exist_ok=True)
        (OUT / "ocr" / f"{a.worker}.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
        return 0

    if a.summary_only:
        saved = [OUT / "ocr" / f"{e}.json" for e in ENGINES]
        md = summarize([json.loads(f.read_text(encoding="utf-8")) for f in saved if f.exists()])
        (OUT / "ocr_summary.md").write_text(md, encoding="utf-8")
        print(md)
        return 0

    docs = [d for d in corpus_docs() if not doc_ids or d.id in doc_ids]
    print(f"{len(docs)} documents: {', '.join(d.id for d in docs)}")
    for d in docs:
        for p in presets:
            sp = scan_path(d, p)
            if not sp.exists():
                make_scan(d.pdf, PRESETS[p], sp)
    results = []
    for eng in [e for e in a.engines.split(",") if e]:
        print(f"== {eng}", flush=True)
        (OUT / "ocr" / f"{eng}.json").unlink(missing_ok=True)
        cmd = [sys.executable, __file__, "--worker", eng, "--presets", a.presets, "--docs", a.docs]
        subprocess.run(cmd, check=False)
        f = OUT / "ocr" / f"{eng}.json"
        results.append(json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"engine": eng,
                                                                                    "error": "worker crashed"})
    md = summarize(results)
    (OUT / "ocr_summary.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
