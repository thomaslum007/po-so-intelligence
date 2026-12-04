# Phase 0 step 0.9: Benchmark report

**Date:** 2026-12-02. **Machine:** Core Ultra 5 125U, 15.5 GB RAM, CPU only, Windows 11.
**Status: preliminary.** No real scanned PO exists yet. All "scans" below are synthetic, made from the
5 native corpus PDFs, and the ground truth is still *draft* (not human-verified). These numbers rank the
engines; they are not accuracy claims (§2.2).

Reproduce: `python bench/ocr_bench.py`, `python bench/odl_bench.py --hybrid`, `python bench/llm_bench.py`.
Raw results stay in the git-ignored `corpus/_bench/`.

## 1. Method

- **Corpus:** 5 single-page POs from 4 customers (CMED, GJSP, GLOBEX ×2, SKCL): 32 line items, 38
  scored header fields. GLOBEX POs are in Japanese.
- **Synthetic scans** (`bench/common.py`, deterministic):

  | Preset | dpi | Degradation |
  |---|---|---|
  | clean300 | 300 | none (render only) |
  | office200 | 200 | blur 0.6 px, grey ink/paper, noise σ 10, JPEG q70 |
  | skew200 | 200 | office200 + 1.0° rotation |
  | poor150 | 150 | blur 0.9 px, faint ink, noise σ 18, JPEG q45, 0.4° rotation |

- **Pipeline:** each engine is plugged into the *unchanged* deterministic pipeline through
  `po_core.documents.ocr.OcrParser` (pages rendered at 300 dpi, deskewed, OCR words converted to PDF points),
  then extraction → normalization → validation with the customer's profile, then the step 0.8 scorer.
  No master data is loaded, so SKU master checks are skipped (see finding B3).
- **Metrics:** word accuracy (native words whose position on the scan is covered by an OCR word with
  identical text), token recall, header and line-field accuracy, lines fully correct, missed/extra lines,
  **silent errors** (wrong value, no issue raised; a missed line counts as flagged only when a blocking
  document-level issue stops the order), blocking issues, seconds per page, peak RAM.
- **Offline check:** each engine runs in a child process with a socket guard that blocks any non-loopback
  connection, Hugging Face offline mode, and proxy variables pointing to a dead local port.

## 2. OCR results (32 lines, 38 header fields per preset)

| Engine | Preset | Word acc | Header | Line fields | Lines fully correct | Missed / extra | Silent errors | s/page |
|---|---|---|---|---|---|---|---|---|
| pdfplumber (native text, baseline) | native | 100% | 100% | 100% | 32/32 | 0/0 | 0 | 0.3 |
| **RapidOCR 3.10** | clean300 | 86.1% | 92.1% | **100%** | **32/32** | 0/0 | **0** | 15.2 |
| | office200 | 86.6% | 92.1% | 97.3% | 31/32 | 1/1 | 6 | 14.1 |
| | skew200 | 86.7% | 92.1% | 97.3% | 31/32 | 1/1 | 6 | 14.0 |
| | poor150 | 73.2% | 55.3% | 56.6% | 7/32 | 5/13 | 11 | 12.6 |
| Tesseract 5.4 psm 6 (eng) | clean300 | 63.5% | 60.5% | 6.4% | 0/32 | 28/0 | 12 | 4.5 |
| Tesseract 5.4 psm 11 (eng) | clean300 | 79.4% | 73.7% | 46.6% | 8/32 | 12/12 | 20 | 4.6 |
| | office200 | 81.4% | 73.7% | 53.4% | 7/32 | 9/5 | 4 | 6.5 |
| Tesseract 5.4 psm 11 (eng+jpn) | clean300 | 79.1% | 76.3% | 43.4% | 8/32 | 13/13 | 21 | 7.2 |
| | office200 | 80.5% | 73.7% | 53.0% | 0/32 | 8/4 | 4 | 9.7 |
| docTR 1.2 (fast_base + crnn_vgg16_bn) | clean300 | 80.3% | 81.6% | 53.0% | 12/32 | 13/14 | 28 | 6.8 |
| | office200 | 80.0% | 68.4% | 35.6% | 4/32 | 15/16 | 30 | 6.7 |
| LiteParse 2.21 + Tesseract | clean300 | 81.2% | 76.3% | 57.5% | 11/32 | 3/2 | 4 | 8.5 |
| | office200 | 80.7% | 60.5% | 34.2% | 0/32 | 12/8 | 13 | 7.9 |
| LiteParse 2.21 + OCRia-nano-1 | clean300 | 83.6% | 65.8% | 63.0% | 17/32 | 8/18 | 7 | 2.5 |
| | office200 | 79.9% | 68.4% | 42.0% | 8/32 | 12/13 | 5 | 1.6 |

Full table with every preset, token recall and blocking-issue counts: `corpus/_bench/ocr_summary.md`.
s/page includes deskew (≈1 s) and the 300 dpi render; RapidOCR's first page also loads its models (5 s).

| Engine | Peak RAM (Python process) | Model load | Network attempts blocked |
|---|---|---|---|
| RapidOCR | 860 MB | 5.4 s | 0 |
| docTR | 1,281 MB | 32 s | 0 |
| Tesseract (child process not included) | 180 MB | 0.3 s | 0 |
| LiteParse + Tesseract / + OCRia-nano-1 | 192 / 385 MB | 0.1 s | 0 |

## 3. Findings

- **B1. RapidOCR is the only engine whose output the pipeline can use on scans.** It reads all 32 lines
  on clean scans and 31/32 on office-quality and skewed scans, including the Japanese GLOBEX headers. The other
  engines read 80% of words but lose whole rows or columns (misread header labels, split or merged words), so
  the table parser misses or mis-assigns lines.
- **B2. Deskew is essential.** Before it was added, a 1° skew gave 0/4 lines and 25 silent errors on CMED with
  Tesseract; after it, the skewed results match the unskewed ones (RapidOCR 31/32 both ways). LiteParse
  does its own rendering, so it does not get our deskew, and it fails on every skewed scan.
- **B3. A character confusion passed every arithmetic check.** RapidOCR's only silent error on office200/skew200 is GJSP
  line 4, a product code with the letter I read with the digit 1 (e.g. `XX-ABCI-0008` → `XX-ABC1-0008`). Quantity, price and amount were right, so
  totals and price arithmetic all reconcile. Only the **SKU master check** can catch this, and it was skipped
  because no master data was loaded (warning only). **Recommendation: for OCR-sourced pages, a skipped or
  failed SKU master check must be blocking.**
- **B4. poor150 is beyond every engine.** Every engine got at most 7/32 lines fully correct, with 11+ silent
  errors (missed lines without a blocking issue). Scans this poor should be rejected at intake by an image-quality
  gate, not processed. That needs a real scan to calibrate.
- **B5. Tesseract:** psm 6 (one block of text) loses the table header on 4 of 5 POs (`TABLE_NOT_FOUND`); psm 11
  (sparse text) is better but still weak. Adding Japanese (`eng+jpn`) did not help the line tables.
- **B6. docTR**'s default recogniser has a Latin-only vocabulary (no Japanese) and misreads numbers, giving
  `NUMBER_PARSE_ERROR` and unknown dictionary values. It is also the slowest to load and uses the most RAM.
- **B7. LiteParse + OCRia-nano-1** is the fastest (≈2 s/page, of which most is LiteParse rendering) and reads
  SKCL perfectly even on office200, but its line results are inconsistent across customers. Its licence
  (LICENSES.md) does not allow production use without a commercial agreement.
- **B8. No engine attempted a network connection** during the runs. This is an in-process guard, not a
  test with the network disabled (that needs an admin-level firewall rule or unplugging, and is still to do).
- **B9.** `import pypdfium2` triggers a *handled* access violation inside PDFium's initialisation; pytest's fault
  handler prints it ("Windows fatal exception: access violation") but tests pass. Harmless; noted so nobody
  chases it.

## 4. OpenDataLoader PDF (method 4)

OpenDataLoader 2.5.24 returns elements (paragraphs, tables, cells) with element-level boxes, **not word boxes**,
so it cannot feed the word-based line-table extractor and fails ADR-003 criterion 1. It was therefore measured
on token recall (native words of 3+ characters found anywhere in its output) and table detection only
(`bench/odl_bench.py`).

| Mode | Input | Token recall (all 5 POs) | Per PO (CMED / GJSP / KAW-1 / KAW-2 / SKCL) | s/doc | Tables found |
|---|---|---|---|---|---|
| local (Java, rule-based) | native PDFs | 511/529 (97%) | 98 / 100 / 92 / 94 / 99% | 1.1–2.0 | 0 / 1 / 1 / 2 / 1 |
| hybrid (docling-fast, local server on 127.0.0.1) | office200 scans | 403/529 (76%) | 59 / 85 / 74 / 73 / 91% | 25–48 | 1 each |

For comparison, RapidOCR's token recall on the same office200 scans is 95.3%.

- **B10.** On native PDFs, local mode adds nothing over pdfplumber (which already gives 100% of words *with*
  boxes) and misses the CMED table entirely. In hybrid mode on scans it reads a quarter fewer tokens than RapidOCR and is 2–3× slower
  per page; it also pulls ~100 extra packages (docling, easyocr, transformers) and a Java runtime.
  **Not recommended** for the extraction path. It could be reconsidered later only as a layout hint
  (table region detection) for profile bootstrapping.

## 5. LLM: Ollama + Qwen3 4B (method 6)

Ollama 0.40.19, `qwen3:4b` (Q4, 2.5 GB file), CPU only, thinking off, temperature 0, JSON-schema output, 8k
context. Input: the native text (rows from `cluster_rows`) inside `<document>` tags, with a system prompt
that treats it as untrusted data. Asked for PO number, PO date, and product code / size / quantity per line,
scored by position against the draft truth (`bench/llm_bench.py`).

| PO | Wall time | Prompt / generated tokens | Generation speed | Header (PO no., date) | Lines found | Line fields correct |
|---|---|---|---|---|---|---|
| CMED-1 | 77.2 s (incl. 8.7 s model load) | 649 / 265 | 5.8 tok/s | 2/2 | 4/4 | 0/11 |
| GJSP-1 | 59.0 s | 797 / 190 | 5.7 tok/s | 2/2 | 4/4 | 12/12 |
| GLOBEX-1 | 49.7 s | 634 / 180 | 5.6 tok/s | 2/2 | 5/5 | 4/14 |
| GLOBEX-2 | 113.0 s | 1071 / 431 | 5.3 tok/s | 2/2 | 12/12 | 25/36 |
| SKCL-1 | 98.2 s | 637 / 351 | 4.5 tok/s | 2/2 | 7/7 | 21/21 |
| **Total** | 50–113 s per PO | | prompt 33–37 tok/s | **10/10** | **32/32** | **62/94 (66%)** |

Memory: `ollama ps` reports 3.9 GB for the loaded model with 8k context. The runner process
(`llama-server.exe`) measured 3.2–3.4 GB resident / 4.5 GB private right after the run. The in-run sampler
looked for processes *named* "ollama" and missed the runner (it reported 38 MB); it now matches the install
path, so the next run will log the peak properly.

- **B11. The LLM finds structure but gets field values wrong.** Header fields and line counts were right on every PO.
  Line fields were wrong in ways no arithmetic check would always catch: on CMED it took a different code column
  and put the description in "size"; on GLOBEX-1 it returned an empty quantity and a code with an extra
  character. GJSP and SKCL were fully right. This confirms §25 rule 4: the LLM must not set values.
- **B12. Too slow for the extraction path anyway:** 1–2 minutes per one-page PO on this CPU, against under
  a second for the deterministic pipeline on native text and ~15 s for RapidOCR on a scan. That is acceptable for its intended
  off-critical-path jobs (profile bootstrapping, fallback suggestions, explanations, Phase 6), where one
  answer per new customer or per flagged field is enough.
- **B13. RAM budget.** RapidOCR (~1.1 GB private) + Qwen3 4B (~4.1 GB private). Concurrency measured on
  2026-12-03, see §8: run them one at a time.

## 6. Recommendation (for ADR-003 / ADR-004)

1. **Native PDFs: keep pdfplumber** (100% on all 5 POs, word boxes, 0.3 s/page). OpenDataLoader adds no value
   here and has no word boxes (B10). **ADR-003: reject OpenDataLoader** for the extraction path.
2. **Scanned pages: adopt RapidOCR (Apache-2.0, models in the wheel, offline) behind `OcrParser`,
   provisionally (ADR-004).** It is the only engine that reads the line tables (32/32 clean, 31/32 office
   quality, skew handled by our deskew). Confirm on at least one real scanned PO before final acceptance.
   Tesseract stays as a fallback/diagnostic option (fast, small, but loses tables). docTR: not adopted.
3. **LiteParse + OCRia-nano-1: not adopted.** Inconsistent across customers, no deskew, and the model licence
   bars production use without a commercial agreement. **ADR-003: reject** (LiteParse with Tesseract is no
   better than Tesseract alone).
4. **Required safeguards before scans go to users** (Phase 1+):
   - For OCR-sourced pages, a skipped or failed SKU master check is **blocking** (B3), configurable per
     profile like other §27 policies. **Built** as policy `ocrSkuMaster` (default `block`); see §7.
   - An **intake image-quality gate** that rejects scans like `poor150` (B4); thresholds calibrated on real scans.
   - OCR cells always carry `source="ocr"` provenance and go to review with their page image.
5. **LLM:** keep Qwen3 4B for Phase 6 roles only (B11, B12). Never as a value source.
6. **Still to do before Phase 0 is closed:** a real scanned PO; a test with the network actually disabled
   (B8); human verification of the draft truth files. (OCR + LLM concurrency: done, §8.)

## 7. Follow-up (2026-12-03): OCR SKU gate

**Built.** New profile policy `ocrSkuMaster` (`block` by default, or `warn`) and a built-in check that runs whether
or not the profile configures a `skuMaster` check. For every line with an OCR-read cell:
- no master data loaded → one blocking document-level `OCR_SKU_NOT_VERIFIED` (the order cannot be approved);
- no SKU could be composed, or the SKU is not in the master → blocking `OCR_SKU_NOT_VERIFIED` on that line, with
  the action "compare the code with the page image (OCR may confuse I/1, O/0, S/5)".
The profile's own `skuMaster` check skips those lines so they are not reported twice.

**Scorer change.** Lines are aligned on their key fields, so a misread product code shows up as a *missed* line
plus an *extra* line. A missed line now also counts as flagged when an unmatched extracted line in the same slot
(between the neighbouring matched lines) carries a blocking issue, because the reviewer must resolve that line
before approval.

**Test** (`bench/sku_gate.py`): RapidOCR on the 15 degraded scans, scored without master data and with a
**stand-in master** holding exactly the SKUs the native-text pipeline extracts from each PO. The stand-in is
optimistic: a real master also holds other SKUs, so a misread could match a real but wrong SKU.

| Preset | Gate issues with stand-in master | False alarms (correct lines flagged by the gate) | Silent errors (no master / master) |
|---|---|---|---|
| office200 | GJSP line 4 (the B3 misread) | 0 | 0 / 0 (was 6 before the gate) |
| skew200 | GJSP line 1 (a misread code) | 0 | 0 / 0 (was 6) |
| poor150 | 13 lines on 3 POs | not assessed (few lines read correctly) | 11 / 11 |

- **B14. The gate catches the B3 misread** and adds no false alarms on correctly read lines. Without master
  data, *every* OCR order is stopped: safe, but OCR orders cannot be approved until the product master is loaded.
- **B15. The gate does not fix poor scans.** On poor150, 11 wrong values remain unflagged, on lines whose SKU was
  read correctly (the line matched on product code, colour and size, so the error is in another field and no line-level check fired). The intake quality
  gate (B4) is still needed.
- Note: with the stand-in master, all orders are still blocked by issues unrelated to OCR (the stand-in has no UOM
  registry, plus the open business questions on CMED price basis, SKCL carton total and GLOBEX-2 rows after the
  total). Native-text runs show the same issues.

## 8. Follow-up (2026-12-03): OCR and LLM at the same time

`bench/concurrency_bench.py`: the same work in three phases. The LLM phase runs the §5 prompt on GJSP-1 and
SKCL-1 with the model already loaded. The OCR phase runs RapidOCR on the five office200 scans with its models
already loaded. The third phase runs both at once (LLM in a background thread). Memory sampled every 0.5 s.

| Phase | Wall time | LLM s/PO (generation speed) | OCR s/page | Peak system memory in use | Ollama private | Python (OCR) private |
|---|---|---|---|---|---|---|
| LLM alone | 108 s | 44 / 64 (7.4–7.6 tok/s) | – | 15.4 GB | 4.1 GB | 0.6 GB |
| OCR alone | 72 s | – | 10–21 | 14.5 GB | 4.1 GB (idle, loaded) | 1.1 GB |
| both at once | 158 s | 32 / 79 (4.5–6.0 tok/s) | 18–43 | 15.4 GB | 4.1 GB | 1.1 GB |

Total RAM 15.8 GB. Before the model was loaded the laptop already used **12.0 GB**, mostly for other apps
(Edge about 7 GB, WebView2 2.2 GB, VS Code 1.9 GB).

- **B16. Running OCR and the LLM together barely helps.** Both are CPU-bound on the same cores (2 performance + 10 efficiency): together,
  OCR pages were 2–3× slower and generation about 30% slower, and the total was 158 s against 180 s back to back
  (about 12% saved). Timing varies by ±30% between runs on this laptop: a first run, discarded, showed the LLM
  *faster* under load, which could only come from a reused prompt cache. **Recommendation: the worker runs one
  heavy job (OCR or LLM) at a time**, with OCR first because it is on the critical path.
- **B17. Memory, not CPU, is the real limit.** The model plus OCR need about 5.3 GB private memory. With a
  normal office workload already using 12 GB, peaks reached 15.4 of 15.8 GB, so Windows had to compress or page.
  For deployment: keep the LLM unloaded unless needed (Ollama `keep_alive`), load it only for Phase 6 features,
  and state a minimum of 16 GB RAM with the browser load in mind (§4 budget). Measured on one laptop only.

