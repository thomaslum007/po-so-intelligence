"""Can OCR (RapidOCR) and the LLM (Ollama + Qwen3 4B) run at the same time on this laptop? (Step 0.9, B13.)

Three phases, same work in each:
1. LLM alone: the ``llm_bench`` prompt on two POs (model kept loaded),
2. OCR alone: RapidOCR on the five ``office200`` synthetic scans,
3. both at once: the LLM work in a background thread while OCR runs in this process.

A sampler records every 0.5 s: system memory in use (total - available), Ollama processes (resident and
private), and this Python process (resident and private). Output: ``corpus/_bench/concurrency.md``.

    python bench/concurrency_bench.py [--model qwen3:4b] [--llm-docs GJSP-1,SKCL-1]

Talks only to Ollama on 127.0.0.1. Run ``ocr_bench.py`` first so the scans exist.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUT, corpus_docs, install_network_guard

MB = 2**20


class Sampler:
    def __init__(self) -> None:
        import psutil

        self.psutil = psutil
        self.me = psutil.Process()
        self.peak: dict[str, float] = {}
        self._stop = threading.Event()

    def _sample(self) -> None:
        ps = self.psutil
        vm = ps.virtual_memory()
        oll_rss = oll_priv = 0
        for p in ps.process_iter(["exe", "memory_info"]):
            exe, mi = p.info["exe"], p.info["memory_info"]
            if exe and mi and "ollama" in exe.lower():
                oll_rss += mi.rss
                oll_priv += getattr(mi, "private", 0)
        mi = self.me.memory_info()
        now = {"system_used": (vm.total - vm.available) / MB, "ollama_rss": oll_rss / MB,
               "ollama_private": oll_priv / MB, "python_rss": mi.rss / MB,
               "python_private": getattr(mi, "private", 0) / MB}
        for k, v in now.items():
            self.peak[k] = max(self.peak.get(k, 0.0), v)

    def __enter__(self) -> Sampler:
        self.peak = {}
        self._stop.clear()
        self._sample()

        def loop() -> None:
            while not self._stop.is_set():
                self._sample()
                time.sleep(0.5)

        self._t = threading.Thread(target=loop, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._t.join()


def _system_used_now() -> float:
    import psutil

    vm = psutil.virtual_memory()
    return (vm.total - vm.available) / MB


def _unload(model: str) -> None:
    from llm_bench import API

    body = json.dumps({"model": model, "keep_alive": 0}).encode()
    req = urllib.request.Request(f"{API}/api/generate", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        r.read()


def main() -> int:
    install_network_guard()  # loopback (Ollama) stays allowed
    from common import BLOCKED
    from llm_bench import _doc_text, chat
    from ocr_bench import scan_path

    from po_core.documents.ocr import OcrParser, make_engine

    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:4b")
    ap.add_argument("--llm-docs", default="GJSP-1,SKCL-1")
    a = ap.parse_args()
    docs = corpus_docs()
    llm_texts = [_doc_text(d.pdf) for d in docs if d.id in a.llm_docs.split(",")]
    scans = [scan_path(d, "office200") for d in docs]

    def llm_work(times: list[float], info: list[str]) -> None:
        for t in llm_texts:
            t0 = time.perf_counter()
            r = chat(a.model, t)
            times.append(time.perf_counter() - t0)
            # prompt tokens actually evaluated (fewer if Ollama reused a cached prefix) and generation speed
            info.append(f"{r.get('prompt_eval_count')}p {r.get('eval_count')}g "
                        f"{r['eval_count'] / (r['eval_duration'] / 1e9):.1f}tok/s")

    parser = OcrParser(make_engine("rapidocr"), force=True)
    parser.parse(scans[0])  # load the OCR models outside the measured phases

    def ocr_work(times: list[float]) -> None:
        for s in scans:
            t0 = time.perf_counter()
            parser.parse(s)
            times.append(time.perf_counter() - t0)

    _unload(a.model)
    time.sleep(3)
    baseline = _system_used_now()
    chat(a.model, "warm-up")  # load the model outside the measured phases
    results = []

    for phase in ("LLM alone", "OCR alone", "LLM + OCR together"):
        llm_t: list[float] = []
        llm_i: list[str] = []
        ocr_t: list[float] = []
        print(f"{phase} ...", flush=True)
        with Sampler() as smp:
            t0 = time.perf_counter()
            if phase == "LLM alone":
                llm_work(llm_t, llm_i)
            elif phase == "OCR alone":
                ocr_work(ocr_t)
            else:
                th = threading.Thread(target=llm_work, args=(llm_t, llm_i))
                th.start()
                ocr_work(ocr_t)
                th.join()
            wall = time.perf_counter() - t0
        results.append({
            "phase": phase, "wall_s": round(wall, 1),
            "llm_s_per_po": " / ".join(f"{x:.0f}" for x in llm_t) or "-",
            "llm_tokens": " / ".join(llm_i) or "-",
            "ocr_s_per_page": " / ".join(f"{x:.1f}" for x in ocr_t) or "-",
            **{f"peak_{k}_mb": round(v) for k, v in smp.peak.items()},
        })
        print(results[-1], flush=True)

    cols = list(results[0])
    md = [f"# OCR + LLM concurrency ({a.model} + RapidOCR, office200 scans)", "",
          f"System memory in use before the model was loaded: {baseline:.0f} MB "
          f"(includes everything else running on the laptop). Network attempts blocked: {len(BLOCKED)}", "",
          "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    md += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in results]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "concurrency.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
