"""Step 0.9 OpenDataLoader PDF benchmark (method 4, ADR-003).

OpenDataLoader returns element/paragraph boxes, not word boxes, so it cannot feed the word-based line-table
extractor (ADR-003 criterion 1). This script therefore measures what it *can* be judged on:
- local mode (Java, rule-based) on the native PDFs: time, element and table counts, token recall
- hybrid mode (local docling server on 127.0.0.1 only) on the ``office200`` synthetic scans: same metrics

    python bench/odl_bench.py [--hybrid]

Run ``ocr_bench.py`` first so the scans exist. Outputs go to ``corpus/_bench/odl*`` (git-ignored).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUT, corpus_docs

JAVA_BIN = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "temurin-jre21" / "jdk-21.0.13.1+2-jre" / "bin"
PORT = 5002


def _walk(node, texts: list[str], kinds: dict[str, int]) -> None:
    if isinstance(node, dict):
        if "type" in node:
            kinds[node["type"]] = kinds.get(node["type"], 0) + 1
        if isinstance(node.get("content"), str):
            texts.append(node["content"])
        for v in node.values():
            _walk(v, texts, kinds)
    elif isinstance(node, list):
        for v in node:
            _walk(v, texts, kinds)


def _convert(src: Path, out: Path, hybrid: bool) -> tuple[float, list[str], dict[str, int]]:
    import opendataloader_pdf

    shutil.rmtree(out, ignore_errors=True)
    kw = {"hybrid": "docling-fast", "hybrid_mode": "full", "hybrid_url": f"http://127.0.0.1:{PORT}"} if hybrid else {}
    t0 = time.perf_counter()
    opendataloader_pdf.convert(input_path=[str(src)], output_dir=str(out), format="json", quiet=True, **kw)
    secs = time.perf_counter() - t0
    texts: list[str] = []
    kinds: dict[str, int] = {}
    _walk(json.loads(next(out.glob("*.json")).read_text(encoding="utf-8")), texts, kinds)
    return secs, texts, kinds


def _wait_port(port: int, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(1)
    return False


def main() -> int:
    from po_core.documents import PdfPlumberParser

    ap = argparse.ArgumentParser()
    ap.add_argument("--hybrid", action="store_true")
    a = ap.parse_args()
    os.environ["PATH"] = f"{JAVA_BIN}{os.pathsep}{os.environ['PATH']}"  # this process and its children only
    os.environ["JAVA_HOME"] = str(JAVA_BIN.parent)

    server = None
    if a.hybrid:
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")  # models must already be cached
        exe = Path(sys.executable).with_name("opendataloader-pdf-hybrid.exe")
        log = (OUT / "odl_server.log").open("w", encoding="utf-8")
        server = subprocess.Popen([str(exe), "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
                                  env=env, stdout=log, stderr=subprocess.STDOUT)
        if not _wait_port(PORT, 300):
            server.kill()
            print("hybrid server did not start; see corpus/_bench/odl_server.log")
            return 1
    rows = []
    try:
        for doc in corpus_docs():
            ref = {w.norm for p in PdfPlumberParser().parse(doc.pdf).pages for w in p.words if len(w.norm) >= 3}
            modes = [("local", doc.pdf, False)]
            if a.hybrid:
                modes.append(("hybrid office200", OUT / "scans" / "office200" / f"{doc.id}.pdf", True))
            for mode, src, hyb in modes:
                if not src.exists():
                    continue
                try:
                    secs, texts, kinds = _convert(src, OUT / "odl" / mode.replace(" ", "_") / doc.id, hyb)
                    got = {t for x in texts for t in x.split()}
                    hit = len(ref & got)
                    rows.append({"doc": doc.id, "mode": mode, "seconds": round(secs, 1),
                                 "token_recall": f"{hit}/{len(ref)} ({100 * hit / len(ref):.0f}%)",
                                 "tables": kinds.get("table", 0),
                                 "elements": ", ".join(f"{k} {v}" for k, v in sorted(kinds.items()))})
                except Exception as e:
                    rows.append({"doc": doc.id, "mode": mode, "seconds": "-", "token_recall": "-", "tables": "-",
                                 "elements": f"failed: {type(e).__name__}: {e}"})
                print(rows[-1], flush=True)
    finally:
        if server:
            server.terminate()
            server.wait(30)
    cols = ["doc", "mode", "seconds", "token_recall", "tables", "elements"]
    md = ["# OpenDataLoader PDF benchmark", "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    md += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in rows]
    (OUT / "odl_summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
