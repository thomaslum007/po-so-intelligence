# Development Plan — PO/SO Intelligence

Based on [BLUEPRINT_v0.2.md](BLUEPRINT_v0.2.md) §24. This file tracks *how* and *in what order* we build; the blueprint defines *what*.

**Current phase:** Phase 7 (hardening) built: steps 7.1–7.7 (ADR-012), in review. Security review with a control, test or stated residual risk per §20 threat (`docs/SECURITY.md`), prompt-injection tests (fake obedient model in CI, real model once), regex safety and render limits, backup/verify/restore and a retention report, offline flow test, acceptance mapping of §23.5 #1–16 (`docs/reports/phase-7-acceptance.md`), install and user guides, §26 status (`docs/DOD.md`). Phases 0–6 as before (ADR-007 to ADR-011). §26 not met / partly met: layouts B and C, a real scanned PO, golden-corpus accuracy against verified truth, logins and roles, the manual network-off check on the target PC. Tests: core 247, server 85; lint clean.
**Last updated:** 2026-12-04

### Progress log

| Step | Status | Notes |
|---|---|---|
| 0.1 Scaffold | ✅ | `.venv` (Python 3.14), `core/` package, pytest + ruff, `.gitignore`, `docs/LICENSES.md`, git init. ADR-001 and ADR-002 accepted |
| 0.2 Data contracts | ✅ | `models.py` (order/line/cell/provenance/issue/raw input); `profiles/model.py` → generated `profiles/profile.schema.json`; Globex draft profile validates. Expression strings, unknown check types and unknown keys are rejected |
| 0.3 Normalization | ✅ | Numbers, dates, delivery terms, dictionaries (with *unconfirmed* entries), code transforms, SKU keys. All §11.1 table cases tested |
| 0.4 UOM engine | ✅ | Registry, effective-dated/versioned pack levels, approved customer overrides, path finding with `Fraction`, inconsistency detection, all §12.7 output and §12.8 rounding policies |
| 0.5 Validation | ✅ | Policy-mapped cell problems, header/line checks, 8 allowlisted check types. Globex A.4/A.5 reproduced; wrong-column variant blocked |
| 0.6 PDF words | ✅ | `po_core.documents`: intake (magic bytes, size limit, SHA-256), `PdfPlumberParser` (words + bbox + font, table border rules), per-page text-layer quality, NFKC matching text, row clustering. `po words <pdf>` CLI. Both Globex POs: 1 page, text layer good, no OCR needed |

| 0.7 Extraction | ✅ A, D / ⏳ B, C | `po_core.extraction`: header rules (label right/below with NFKC + glued labels, value prefixes, multi-line values, regex with `value` group, region, totals from the total row); table parser (header anchors, column boundaries from drawn borders → whitespace valleys → midpoints, row classification incl. spreadsheet overflow comments, rows-after-total guard, multi-page continuation); layout D product groups + size-attribute flag. `po_core.pipeline.process` and `po extract` CLI. **Both real Globex POs extract correctly**; GLBX 2 totals and price arithmetic reconcile. Layouts B (size matrix) and C (grouped) raise a blocking `LAYOUT_NOT_IMPLEMENTED` until a real sample exists |

| 0.8 Ground truth + scorer | ✅ tooling / ⏳ corpus | `po_core.scoring`: `<name>.truth.json` format (null = undecided, not scored; `draft`/`verified` status), in-order line alignment, header/line-field/line-level accuracy, missed/extra lines, **silent errors** (wrong with no issue: critical-escape proxy). `po score <folder>` writes a markdown report; `po truth-template` pre-fills a DRAFT truth file. Globex: 2 draft truth files transcribed from the PDF text → 100% with 0 silent errors. **This is not an accuracy claim**: the same 2 POs were used to build the profile, and the truth is not human-verified |

| 0.9 Benchmarks | ✅ synthetic / ⏳ real scan | `po_core.documents.ocr`: `OcrParser` (native first, OCR only weak pages, 300 dpi, deskew, pixel→point, `source="ocr"`) with Tesseract / RapidOCR / docTR engines, `LiteParseParser`. Harness in `bench/` (child process per engine, network guard, peak RAM, 4 synthetic scan presets). **RapidOCR** 32/32 lines on clean, 31/32 on office/skewed scans; others 0–17/32. OpenDataLoader: no word boxes. Qwen3 4B: headers 10/10, line fields 62/94, 50–113 s/PO. Full results and findings B1–B13: [phase-0-benchmarks.md](reports/phase-0-benchmarks.md). Scorer: a missed line is flagged only if a blocking document-level issue exists or a blocking issue sits on the extracted line in its slot. **2026-12-03:** policy `ocrSkuMaster` (default `block`) + built-in `OCR_SKU_NOT_VERIFIED` check; catches the B3 misread with no false alarms (report §7). OCR + LLM together saves ~12% time and pushes RAM to 15.4/15.8 GB, so run one at a time (§8) |
| 0.7+ More customers | ✅ draft | Profiles + draft truth for **SKCL**, **GJSP** (an ACME sales contract), **CMED**. New declarative features: touching-word merge, separated-colon labels, multi-row table headers (`headerRowsAbove/Below`), `dataRequires` + continuation rows, `derive` regex rules (split code/barcode, colour/size from description), separator rows ignored, quantity+UOM totals, `rowArithmetic` with a constant. All 5 POs score 100% against draft truth (not an accuracy claim, same reasons as 0.8) |

### 0.9 smoke test (CMED-1 page 1, rendered at 300 dpi; token recall vs the native text layer, ≥3-char tokens)

Crude sanity numbers, **not** the benchmark: one clean synthetic "scan", exact-token matching.

| # | Method | Runs offline after install | Time | Boxes | Token recall |
|---|---|---|---|---|---|
| 1 | RapidOCR 3.10 + onnxruntime (PP-OCRv6 small, bundled) | yes | 10.7 s (incl. model load) | 74 line segments | 92% |
| 2 | docTR 1.2 + PyTorch CPU | yes (weights cached after first download) | 49.3 s (incl. download) | 160 words | 82% |
| 3 | Tesseract 5.4 (`--psm 6`) | yes | 1.4 s | 159 words | 84% |
| 4a | OpenDataLoader 2.5 local (Java) on the *native* PDF | yes | 2.0 s | 36 elements (no word boxes) | 98% (reads the text layer; not OCR) |
| 4b | OpenDataLoader hybrid (docling, RapidOCR, forced OCR) on an image-only PDF | yes (models cached) | 23.4 s | 40 paragraphs, 2 tables / 39 cells | 92% |
| 5 | LiteParse 2.21 + OCRia-nano-1 | yes | 2.2 s | 75 items, 156 word boxes | 79% |
| 6 | Ollama 0.40 + Qwen3 4B (native text → JSON) | yes | 37.9 s, 8.2 tok/s | n/a | PO number right; **quantities wrong** (returned item codes) |

Offline behaviour was not proven with the network disabled. That test is part of the benchmark (LiteParse's
licence reserves remote restriction rights; docling/HF and docTR download on first use).

### Findings from SKCL / GJSP / CMED

| # | Finding | Handling |
|---|---|---|
| F12 | SKCL: carton numbers are split into touching words (`1` + `,820`) | `cell_text` glues words with < 0.6 pt gap on the same line |
| F13 | **SKCL prints total cartons 1,820, but the rows sum to 1,900** (= 95,000 pairs / 50). Every row passes 50 × cartons = pairs | Blocking `COLUMN_TOTAL_MISMATCH`. Business question: which is right? |
| F14 | SKCL has no product code, only a name; pack size is printed only in the header `50PRS/CTN` | productCode = name (until a mapping exists); `rowArithmetic` constant 50 |
| F15 | GJSP document is an **ACME-issued sales contract**, not the customer's PO. Labels use a separate colon column; header labels wrap over 3 rows; date has no label | Separated-colon labels; `headerRowsAbove/Below`; date by regex. Business question: is this the order source? |
| F16 | CMED: each line is 2 printed rows (codes/qty/price, then description); quantity carries its unit (`9,800 boxes`); colour/size only inside the description, with typos (`Nitlile`, `Freewhite`) | `dataRequires` + continuation, `derive` rules |
| F17 | **CMED unit price is not per box**: 9,800 × US$89.550 ≠ US$87,759.00 (it is per 10 boxes, or US$8.955/box) | Blocking `PRICE_ARITHMETIC_MISMATCH` on all 4 lines; never guessed. Business question: price basis? |
| F18 | CMED uses Japanese size `SS`; box = `(300pcs)` per description | Unconfirmed dictionary entries SS→XS, boxes→BOX300 |

### Known gaps from 0.7

- **Layouts B and C** are not built yet. They are deferred until a real customer PO needs them, so they can be tested against real data, not guesses.
- **Multi-page tables** are implemented (repeated headers skipped, continuation pages without a header reuse columns) but untested on a real multi-page PO.
- **Profile regexes** run on short rows (max 2,000 chars) with a 200-char pattern limit, but Python's `re` has no timeout. Approved profiles are admin-controlled; a timeout-capable engine is a Phase 7 hardening item.
- **Header label search** takes the first match top-down outside the table. It is fine for Globex; a profile can add `region` hints if a label repeats.

### Findings from the real Globex POs (corpus/GLOBEX)

`GLBX 1.pdf` = PO GX00000001 (the Appendix A benchmark). `GLBX 2.pdf` = PO GX00000002-2 (27-Oct-25). Both are Excel exports.

| # | Finding | Impact on spec / profile (handle in 0.7) |
|---|---|---|
| F1 | Real labels are `F・O№`, `Item№`, `ｃｔｎ Q'TY` (full-width), `SHIPMENT：` (full-width colon) | A.6 aliases are wrong. Match on NFKC text (`F・ONo`, `ItemNo`, `ctn`, `:`) |
| F2 | Delivery is `SHIPMENT：ETD Shortest Delivery Time` in GLBX 1 but `SHIPMENT： The earliest schedule` in GLBX 2 | The label is `SHIPMENT`. `ETD`/`ETA` is an optional value prefix that sets the delivery type. Needs a profile field for value prefixes |
| F3 | REMARKS runs over several lines (`Special Layering…` / `unit price include packing charge.` / `20 FCL`) | Header text fields need multi-line capture (continue while the following lines are indented under the value) |
| F4 | GLBX 2 has 3 products (PS2035B/W/P) × 4 sizes in one table; the description repeats per product | Layout D groups must reset when the product code changes |
| F5 | GLBX 2 prices are per UOM unit (`$5.0625` per `/250P`; 1,000 × 5.0625 = 5,062.50) | Enables `priceArithmetic`. `ctn Q'TY` is **blank** (not 0) on zero-quantity rows |
| F6 | GLBX 2 has a comment row inside the table (`Packing style:One Direction NEW Box Size`) | Row classification: comment row, kept as a line note, not a line |
| F7 | **GLBX 2 has 8 `#2060` rows after the `total` row** (Inner Box / Out Carton, XS–L, quantities in `pcs` in the ctn column) | The draft rule `stopAfterTotal` would **silently drop them**. Rows after the total must be captured as a second table or flagged, never discarded. Business question: are these packaging-material order lines? |
| F8 | Incoterm with a place: `FOB KLANG` | Capture incoterm + named place |
| F9 | Page sizes differ (Letter vs A4), and so do coordinates | Profiles must anchor on labels and header words, not fixed regions |
| F10 | Excel cell borders are present as drawn rules and match the columns exactly | Use vertical rules for column boundaries when present, header midpoints otherwise |
| F11 | Price in GLBX 1 is `$0.000`, and per-row descriptions differ from A.4 (`(AQL1.5)` sits on the S row) | The A.4 tables are approximately right; the PDF is the ground truth |

### Known gaps (carried forward, not hidden)

- **Header-level UOM statement** (§12.4 source #3) is not implemented: the profile has no field for it yet.
- **zeroQuantity = "drop"** only raises an info issue. Actually dropping the line belongs to the extraction step (0.7).
- **columnTotal compareIn "base"** sums base quantities and assumes the printed total is already in the base UOM. A printed-total UOM field is needed for mixed-UOM POs.
- **Weight-spec flag** (A.3, §27 #7) and product-group assembly belong to layout D extraction (0.7).
- **Conversion snapshot at approval** (§12.6): the full trace is already stored on each line; freezing it at approval is Phase 3.
- **Unconfirmed dictionary entries** (e.g. LL→XL) raise a *non-blocking warning*, matching A.4. Decide whether they should block until confirmed.
- **A.5 wording:** in the wrong-column case, rows 1–4 fail arithmetic. Row 5 (20 × 0 = 0) passes either way, so "every row fails" is slightly overstated. The column-total check still blocks.

---

## 1. Guiding approach

1. **Logic before PDFs.** The highest-risk correctness code is normalization, UOM conversion and validation. It is pure logic and can be fully unit-tested from Appendix A before a single real PDF is parsed.
2. **Ground truth before accuracy claims.** No accuracy number is reported without hand-labelled ground truth (§23.1).
3. **Globex GX00000001 is the first end-to-end target.** It exercises Layout D, a UOM typo, a zero-qty row, a non-date delivery term, and the wrong-column trap.
4. **One domain core, many callers.** CLI (Phase 0), API (Phase 1+) and regression runner all call the same Python package (see ADR-001).
5. Each phase ends with a written report in `docs/reports/phase-N.md` and a review before the next phase starts.

## 2. Environment setup (prerequisite)

| Item | Status | Action |
|---|---|---|
| Git | ✓ 2.55 | `git init` once the scaffold is agreed |
| Node 24 / Bun 1.3 | ✓ | Frontend (Vite/React) from Phase 1 |
| Python | 3.14 only | Verify OCR wheel support; install 3.12/3.13 user-level if needed (ADR-002). Consider `uv` for env and lockfile management |
| Ollama | ✗ | User-level Windows install; pull candidate model (Qwen3 4B, quantized) in step 0.9 |
| Tesseract | ✗ | Check whether the Windows installer needs admin rights; otherwise use a pip-only OCR candidate first |

**Hardware note.** The Core Ultra 5 125U is a 15 W mobile CPU, so LLM throughput on CPU will be modest. Step 0.9 measures it. This is acceptable because the LLM is off the critical path for profiled customers.

## 3. Proposed repository layout

```
/
├─ CLAUDE.md
├─ docs/                    blueprint, plan, decisions, licenses, reports, ER diagram, API spec
├─ core/                    Python package `po_core` — the deterministic domain core
│  ├─ src/po_core/
│  │  ├─ models/            header, line, product group, provenance, issue (Pydantic)
│  │  ├─ documents/         DocumentParserAdapter, OCRAdapter, word/bbox types, text-layer quality
│  │  ├─ profiles/          JSON Schema, loader, validator
│  │  ├─ extraction/        header rules, table locator, columns, rows, row classification, layouts A–D
│  │  ├─ normalize/         numbers, dates, delivery terms, dictionaries, code transforms
│  │  ├─ uom/               registry, pack hierarchy, overrides, conversion engine, output/rounding policies
│  │  ├─ validation/        check registry (allowlisted check types), header/line/arithmetic checks
│  │  ├─ masterdata/        MasterDataAdapter (CSV import)
│  │  ├─ llm/               LLMRuntimeAdapter (Phase 0.9 benchmark, Phase 6 features)
│  │  └─ cli.py             `po extract`, `po score`, `po bench-ocr`
│  └─ tests/
├─ server/                  Phase 1 — FastAPI API, queue, persistence (ADR-001)
├─ web/                     Phase 1 — React + Vite + TS
├─ profiles/                customer profile JSON (versioned; real ones may be git-ignored)
├─ tests/fixtures/          synthetic POs + ground truth (committable)
├─ corpus/                  REAL customer POs + ground truth — git-ignored
└─ data/                    master data, DB, runtime storage — git-ignored
```

---

## 4. Phase 0 — Feasibility spike (detailed)

Goal (§24): a command-line vertical slice with measured accuracy against hand-labelled ground truth. There is no web UI in this phase.

| Step | Work | Depends on | Output / done when |
|---|---|---|---|
| **0.1 Scaffold** | Repo layout, `pyproject.toml`, pytest, ruff, `.gitignore` (corpus/, data/), git init. Verify Python version (ADR-002). Start `docs/LICENSES.md` | — | `pytest` runs green on an empty suite |
| **0.2 Data contracts** | Pydantic models for Word/Page, OrderHeader, ProductGroup, OrderLine, CellProvenance, ValidationIssue. Profile **JSON Schema v0** (Globex A.6 must validate; row-arithmetic as structured data, not an expression string) | 0.1 | Schema + models with tests; Globex draft profile in `profiles/` |
| **0.3 Normalization** | Numbers (configurable separators, exact Decimal, ambiguity flag), dates (profile formats, 2-digit-year policy, ambiguity), delivery terms, dictionaries with unknown-value policy, declarative code transforms | 0.2 | Unit tests incl. every row of the §11.1 table |
| **0.4 UOM engine** | UOM registry, pack hierarchy, customer overrides, path-finding conversion with `Fraction`, output policies (as-ordered / fixed / base / largest-whole / multi), rounding policies, conversion trace | 0.2 | Unit tests reproduce §12.5 and §12.7 Globex figures exactly |
| **0.5 Validation** | Check registry; header, line and arithmetic/reconciliation checks (§13); issues with severity + blocking | 0.3, 0.4 | Synthetic Globex order (A.4) produces exactly the A.4/A.5 issues; the wrong-column variant fails row arithmetic + totals |
| **0.6 PDF words** | `DocumentParserAdapter` on pdfplumber (license check first); per-page text-layer quality detection | 0.1 | Words + bboxes dumped for Globex PDF |
| **0.7 Extraction** | Header label-anchor rules; table locate → column x-ranges → row clustering → row classification → layout handling (D first, then A, B, C); provenance on every cell | 0.2, 0.6 | `po extract globex.pdf` → JSON matching Appendix A |
| **0.8 Ground truth + scorer** | Ground-truth file format; label the corpus; `po score` reports field- and line-level accuracy per customer | 0.7, corpus | Accuracy report for all collected POs |
| **0.9 Benchmarks** | OCR: Tesseract vs RapidOCR (for PaddleOCR) vs docTR vs **LiteParse + OCRia-nano-1** on **scanned line tables** (word-box accuracy, time, peak RAM, license). Parsers: pdfplumber vs **OpenDataLoader PDF** (local + hybrid) on native POs (ADR-003; needs Java 11+). LLM: Ollama + Qwen3 4B (tok/s, RAM, draft-profile quality on 1–2 customers). Check whether OCR + LLM can run concurrently | 0.6, scans | `docs/reports/phase-0-benchmarks.md` with a justified OCR choice |
| **0.10 Report** | Accuracy per customer/field, LLM-needed rate for repeat customers, hardware adequacy, design changes → DECISIONS.md | all | `docs/reports/phase-0.md`; exit review |

Steps 0.3–0.5 need **no real documents**, so they can start immediately while the corpus is being collected.

### Inputs needed from the business for Phase 0

1. **Globex PO GX00000001** (PDF) → `corpus/GLOBEX/`.
2. **Corpus:** 3–4 highest-volume customers, ~10 POs each, covering ≥ 2 layout types, at least one multi-page PO and at least one scanned PO.
3. **Product master extract** (CSV/XLSX) for those customers' products: codes, colour/size variants, pack hierarchy, sellable UOMs.
4. Early answers to §27, especially #2 (SKU format), #3 (case vs carton), #6 (LL→XL), #8 (zero qty), #14 (baseline keying time). Until answered, these use configurable defaults and are flagged in output.

---

## 4a. Phase 1 — Application foundation (detailed, 2026-12-03)

Goal (§24): the app runs locally; documents can be uploaded and processed through the queue; results persist.
Started before Phase 0 is formally closed (step 0.10 report and the items that need business input: a real scan,
verified truth, §27 answers). Decisions in ADR-005.

| Step | Work | Done when |
|---|---|---|
| **1.1 Server scaffold** | `server/` package `po_server` (FastAPI). Settings from `PO_*` environment variables, loopback-only bind (refuses any other host: no authentication exists yet, §20), Host-header allowlist against DNS rebinding, rotating log file with ids and hashes only (never document text), `GET /api/v1/health` | `po-server serve` answers on 127.0.0.1 |
| **1.2 SQLite + migrations** | stdlib `sqlite3`, numbered SQL migration files applied in order and recorded in `schema_migrations`; WAL, foreign keys on. First schema: customers, customer_profiles, documents, processing_tasks, extractions, document_pages, order_lines, validation_issues, audit_events, app_settings. ER diagram in `docs/ER.md` | fresh DB migrates; re-running is a no-op |
| **1.3 Profiles + storage** | Import `profiles/<CUST>/v<N>.json` (schema-validated, immutable: same version with different content is refused). Originals stored content-addressed by SHA-256 under `data/documents/`, read-only. Upload: streamed with a hard size limit, type by magic bytes, customer selected by the user (§19) | upload stores the file once and records uploader/time/name/hash |
| **1.4 Queue + worker** | `processing_tasks` in SQLite. One worker **process** (one heavy job at a time, B16/§4), supervised by the server: per-task timeout, crash → task failed and worker restarted, tasks left running at startup are re-queued or failed. Worker runs `po_core.pipeline.process`; OCR engine is a setting (`none` until ADR-004 is accepted) | Globex PDF uploaded → processed → lines in DB |
| **1.5 Results + API** | Each processing run creates a new immutable extraction: header, one row per order line (key columns + cells with provenance), issues, page metadata. Document status per §16.5. Endpoints from §22: customers, profiles, documents (upload/list/get/file/process/cancel/retry/order/issues), tasks. OpenAPI exported to `docs/api/openapi.json` | API tests green; OpenAPI committed and checked by a test |
| **1.6 Web shell** | `web/` React + Vite + TypeScript: upload (customer, file, test mode), document list with live status, document detail (header, lines, issues). Vite dev server proxies `/api`; the built app is served by FastAPI | upload → see lines in the browser |
| **1.7 Grid spike** | Small spike for Phase 3: PDF page render (pdf.js) with a bbox highlight from a cell's provenance; grid library licence check | short note in DECISIONS |

**Phase 1 progress (2026-12-03).** 1.1–1.6 ✅. `po-server serve` runs the API on 127.0.0.1 with one supervised
worker process. The 5 real corpus POs upload, process through the queue (2 s for all 5) and persist with the same
line counts and issues as the `po extract` CLI. The web shell shows the list and detail pages (checked in headless
Edge). The 27 server tests use only the synthetic TESTCO fixture: guards (loopback, Host header, client header),
upload limits and type sniffing, content-addressed read-only storage, duplicate file/PO detection, reprocessing as
new extractions, cancel/retry, crash/timeout supervision, an end-to-end run with the real worker process, and an
up-to-date OpenAPI check. Found while smoke-testing: on Windows the venv `python.exe` is a launcher whose child is
the real worker, so crash detection must not compare PIDs (fixed, tested).
**1.7 (2026-12-03):** ✅ spike done: pdf.js page render with an evidence box from cell provenance, exact on 3 customers' POs, next to a TanStack Table v9 grid (read-only, `#/documents/<id>/review`). Findings and open points in ADR-006.
**Not done yet:** backup/restore and retention (Phase 7); OCR stays off by default until ADR-004 is
accepted; no authentication (loopback only, by design for Mode A).

## 4b. Phase 2 — Profiles and master data (detailed, 2026-12-03)

Goal (§24): profiles and master data can be created, versioned and approved via the UI. No real product master
extract exists yet, so the import format is **synthetic** (`docs/MASTER_DATA_FORMAT.md`) and will be adapted when an
extract arrives.

| Step | Work | Done when |
|---|---|---|
| **2.1 Master data import (core)** | `po_core.masterdata`: read an XLSX workbook (sheets UOMs, Products, Variants, PackLevels) or a folder of CSVs into `MasterData`, with row-level problems: missing columns, unregistered UOMs, unknown products, duplicate keys, non-positive or float-typed factors, **inconsistent conversion cycles** (two paths giving different factors). Never guesses; errors block activation | synthetic workbook imports; every problem type tested |
| **2.2 Master data in the server** | Migration 0002: master versions (draft → active → retired, one active), UOMs, products, variants, pack levels, customer pack overrides (draft → approved → retired, §12.3). The worker uses the active version plus approved overrides; each extraction records the master version used | upload workbook → activate → SKU checks run against it |
| **2.3 Profile lifecycle** | §8.1 statuses draft → testing → pendingApproval → approved → retired; approved versions immutable; edits only on draft/testing; new version from an existing one; one *active* approved version per customer; rollback to an earlier approved version; production uploads use the active version, test-mode uploads may pick any version. Schema validation endpoint for the editor. Audit history endpoint | lifecycle and immutability tested through the API |
| **2.4 UI** | Customers/profiles page with versions and lifecycle actions; profile editor (JSON with live schema validation, plus forms for policies and dictionaries); master data page (import, problems, activate, UOM registry, overrides with approval); audit history | exit criterion demonstrated in the browser |

**Status (2026-12-03):** all four steps built and tested on synthetic data.
- 2.1: `po_core.masterdata` (16 tests). 2.2: migration 0002, `po_server.master_store`, worker `MasterCache`,
  CLI `import-master` / `activate-master`. 2.3: `po_server.profile_store`, lifecycle/validate/audit endpoints.
- 2.4: pages `#/customers`, `#/customers/<code>`, `#/profiles/<id>` (forms + JSON editor with live validation),
  `#/master`, `#/master/<id>`, `#/audit`; upload form shows the active profile and lets test mode pick a version.
- Exit criterion checked against a running server (synthetic TESTCO data): an invalid workbook is kept with its
  problems and cannot be activated; a valid one is activated; a PO whose SKU is missing from it becomes an exception
  (`SKU_NOT_IN_MASTER`, line 3); an inconsistent pack override is refused. The pages were checked by screenshots;
  the setup steps were driven through the API, not by clicking, so button wiring is covered by typecheck only.
- Decisions: ADR-007 (file imports are drafts, DB status authoritative, rollback re-activates, overrides).

Deliberately not in Phase 2: the regression gate before approval (§8.1 last bullet) needs the Phase 5 runner, so
approval records "regression gate not run" in the audit log; separation of duties needs authentication (Mode A has
none: the OS user is recorded); a visual table-config editor (the JSON editor covers it; teach-by-click is Phase 5).

## 4c. Phase 3 — Review and approval (detailed, 2026-12-03)

Goal (§24): a reviewer can take a processed PO, check it against the original, correct it, and approve or reject
it. Spec: §16 (layout, grid, bulk correction, statuses, approval rules), §12.6 (conversion snapshot), §12.8
(converted values read-only), §17.1 (every correction recorded).

**Core idea.** A correction never edits a stored value. It is a recorded event ("line r3, colour: was `NVY`, now
`NAVY`, by X, reason Y"). The order is rebuilt from the stored raw extraction plus all corrections, using the same
deterministic normalization, conversion and validation code, with the same profile and master data version as the
extraction it corrects. Each rebuild is a new immutable extraction (`kind = review`) linked to its parent, so the
history is complete and approval points at one exact version.

| Step | Work | Done when |
|---|---|---|
| **3.1 Corrections in core** | Stable line keys (`r1…` from the document, `a1…` for added lines). `po_core.review`: a `Corrections` model (header cell edits, line cell edits, added lines, deleted lines, each with editor/time/reason) applied inside `assemble`. Manual input is parsed in a **canonical** form, not the document's: numbers `1234.5` (no thousands separator), dates `YYYY-MM-DD`, dictionary fields accept a dictionary key or one of its values, UOMs must be in the dictionary or the master registry; anything else is a problem, never a guess. Derived values (SKU key, base quantity) recompute and cannot be edited. `reconcile()` gives the banner summary per profile check | unit tests: edit, add, delete, unknown/ambiguous input, converted value refused, edited cell keeps evidence and original |
| **3.2 Server** | Migration 0003: `extractions.raw_json`, `parent_extraction_id`, `kind`; `order_lines.line_key`; `corrections` table; `approvals` table (snapshot); document `approved/rejected` fields. Endpoints: `POST /documents/:id/corrections` (a batch, so bulk "apply to all matching rows" is one revision), `GET /documents/:id/corrections`, `GET /documents/:id/revisions`, `POST /documents/:id/approve`, `/reject`. Approval rules §16.6: no approval in test mode; blocking issues stop approval unless the setting `allow_blocking_override` is on and a reason is given (never for `PROFILE_NOT_APPROVED`); approval stores the conversion snapshot (§12.6: master version, overrides, per-line path and factors); approved and rejected documents are immutable | API tests for each rule; stale-revision check (corrections must name the revision they were made on) |
| **3.3 Review UI** | Replace the step 1.7 spike: PDF viewer (pages, zoom) + header panel + line grid (TanStack Table) + reconciliation banner + issues list. Click a cell → evidence box; keyboard navigation; inline edit (Enter/F2, Esc, Tab); converted values read-only with the conversion path on hover; add/delete line with reason; after an edit, offer "apply to all N matching rows"; approve/reject dialogs; correction history | golden-corpus POs processed, corrected and approved in the browser |

**Status (2026-12-03):** steps 3.1–3.3 built.
- 3.1 `po_core.review` (corrections, canonical manual input, acknowledgement of reading problems, `reconcile`),
  `pipeline.rebuild`, stable line keys; 15 tests. 3.2 migration 0003, `po_server.review_store`, endpoints for
  corrections, revisions, approve, reject; 11 tests. 3.3 new review screen (`#/documents/<id>/review`).
- Browser check (synthetic PO, real clicks and typing in headless Edge): fixed a misread quantity and an unknown size
  in the grid, the banner went from ✗ to ✓, both blocking issues cleared, approved; history shows both corrections.
- Golden corpus (real POs, scratch data, reviewer simulated from draft truth files through the API, not the browser):
  2 of 5 approved; 3 correctly refused, each needing a business answer (ADR-008). The exit criterion "a reviewer can
  process the golden corpus end-to-end" is therefore met for the mechanism, not for all 5 documents.

Deliberately not in Phase 3: split/merge rows (add + delete + edit covers it for now); sort/filter/group in the grid
(PO grids are tens of lines); teach-by-clicking (§16.4) and dictionary/suggestion proposals (§16.3 second half,
§17.3) are the Phase 5 learning loop, so corrections are stored with enough detail to feed it; reviewer roles and
override rights need logins, so override is one setting; reopening an approved order (new record version) waits
for export (Phase 4) to define what "superseded" means downstream.

## 4d. Phase 4 — Export (detailed, 2026-12-03)

Goal (§24): approved orders export correctly to at least two destination templates. Spec: §18 (templates, required
content, rules), §12.7–12.8 (output and rounding policies, already in `po_core.uom.output`), §12.6 (snapshot).

| Step | Work | Done when |
|---|---|---|
| **4.1 Templates and rows (core)** | `po_core.export`: declarative template JSON validated by JSON Schema (format `csv`/`xlsx`/`json`, one row per line item, column list from an **allowlist of sources**, quantity columns that always emit quantity **and** UOM with an output + rounding policy, decimal places, CSV options). Rows are built from the approved data; quantities are converted with the master data version and overrides recorded at approval, so a later master-data change never changes an export. A conversion the policy cannot express (e.g. 7 BOX100 into whole CTN with rounding "reject") fails the export with the line named; nothing is partially written | unit tests per policy, per format, text cells keep leading zeros, formula-like text is neutralised |
| **4.2 Writers** | CSV (UTF-8 with BOM, delimiter configurable), XLSX (openpyxl: codes as text cells, real date cells, numeric quantities with fixed decimals, header row, frozen panes), JSON (decimals as strings). Untrusted PO text starting with `= + - @` never becomes a formula | files open in Excel/LibreOffice as intended (checked by reading them back) |
| **4.3 Server** | Migration 0004: `export_templates` (name + version, immutable; new content = new version; retire), `exports` (log: template version, filter, document ids, user, time, file hash, row count, test flag). Files stored read-only under `data/exports/`. Endpoints: templates CRUD-by-version + validate, `POST /exports`, `GET /exports`, `GET /exports/:id/file`. Approved only by default; unapproved data needs `include_unapproved` and the file is watermarked on every row (§18.3). Two synthetic example templates imported from `export-templates/` on start | API tests: approved-only filter, watermark, log entry, template immutability |
| **4.4 UI** | Export page: pick template, filter (customer, approval date), see the approved orders that match, export, download; export log; template list with JSON view, new version from JSON with live validation | two templates exported from the browser |

**Status (2026-12-03):** steps 4.1–4.4 built.
- 4.1/4.2 `po_core.export`: template model and schema, row building with output and rounding policies, CSV, XLSX and
  JSON writers; 9 tests (each policy, all-or-nothing failure, mixed packs as split rows, formula text neutralised,
  leading zeros kept, real date cells, watermark).
- 4.3 migration 0004, `po_server.export_store`, endpoints under `/export-templates` and `/exports`, two synthetic
  example templates in `export-templates/`; 8 tests (approved only, logged test export, rejected never, master data
  from approval, corrected revision exported, template immutability, append-only log).
- 4.4 Export page (`#/exports`) and template view/editor. Browser check (synthetic POs, headless Edge, real clicks):
  two approved orders exported to `erp-order-lines` (CSV, 6 rows) and `warehouse-packs` (XLSX, 8 rows: 1200 PCS of
  an item with 1000-piece cartons became 1 CTN + 200 PCS), then a test export with one unapproved order (12 rows, all
  watermarked); files read back and checked.
- Not checked: the files in a real ERP or warehouse system (no real layout yet, §27); real POs were not exported.

Deliberately not in Phase 4: policy precedence beyond the template (§12.7: customer / product type / global
defaults) — every quantity column states its own policy until those settings exist; scheduled or pushed exports
(files are downloaded); other row grains (one row per order); retention (§27 #13).

## 4e. Phase 5 — Learning loop and regression (detailed, 2026-12-03)

Goal (§24): a correction becomes an approved profile version via regression, and rollback works. Spec: §17
(corrections and controlled learning), §16.3–16.4 (bulk correction, teach by clicking), §8.1 (regression gate),
§23.1/§23.3 (golden corpus, regression tests), §21 (`rule_suggestions`, `regression_corpus`, `regression_runs`).

| Step | Work | Done when |
|---|---|---|
| **5.1 Regression corpus and runner** | `regression_corpus`: per customer, a stored document plus ground truth (the §23.1 truth format), immutable entries (retire + add = new corpus version). Truth comes from an **approved order** (the reviewer checked every value) or from an imported truth file. `regression_runs`: run a profile version over the customer's corpus in the worker, with the baseline (the active approved version) on the same documents and the same master data; field-level and line-level accuracy with `po_core.scoring`; every field that was right with the baseline and is wrong now is a **regression** | runner tests: improvement, regression, missing corpus document |
| **5.2 Regression gate (§8.1)** | Approving a profile version needs a finished run of exactly that content (hash) on the current corpus, with every regression explained (reason, who, when). No corpus yet: approval allowed and recorded as "no regression corpus" | approve refused / allowed in each case |
| **5.3 Suggestions (§17)** | When an order is approved, its confirmed dictionary corrections (colour, size, UOM: raw text → corrected value) become **suggestions**, grouped per customer and change, with every supporting example. Teach by clicking (§16.4): the reviewer draws a box on the document and assigns it to a header field; the record is corrected and a header suggestion (label alias when a label sits left of the box, else a page region) is created. Suggestions are never applied automatically: the admin approves a selection, which creates **one new draft profile version**; or rejects with a reason | unit tests per suggestion type; NVY → NAVY end to end |
| **5.4 Version comparison** | Field-by-field diff of two profile versions (JSON paths) and of their regression results | diff test |
| **5.5 UI** | Customer page: suggestions (approve selected / reject), corpus (add approved orders, import truth), regression runs with results and explain-regression; profile editor: run regression, compare with another version, approval shows the gate; review screen: teach mode (draw a box, pick a field) | browser check: correction → suggestion → draft → regression → approve → rollback |

**Status (2026-12-03):** steps 5.1–5.5 built.
- `po_core.learning`: dictionary suggestions from confirmed edits, teach-by-clicking header suggestions (alias or
  region), applying suggestions to profile JSON, JSON diff, regression comparison; 6 tests.
- Migration 0005, `po_server.learning_store` (corpus, runs in the worker, explanations, the §8.1 gate in
  `profile_store.transition`, suggestions recorded at order approval, teach), endpoints under `/customers/:code/corpus`,
  `/profiles/:id/regression-run`, `/regression-runs`, `/profiles/:id/gate`, `/profiles/:id/diff`, `/suggestions`,
  `/corrections`, `/documents/:id/teach`; 6 tests including the exit scenario.
- UI: suggestions and corpus on the customer page; regression runs, gate and version comparison on the profile
  page; run page with explain-regression; Teach mode in the review screen's document viewer.
- Browser check (synthetic PO with size "LG", headless Edge, real mouse): drew a box around the PO number and
  assigned it (correction + region suggestion); the reviewer's LG → L correction on the approved order became a
  dictionary suggestion; added the approved order to the corpus; created v2 from the suggestion; the gate blocked
  approval until the run; the run showed 4 improvements and 0 regressions (line fields 12/12 vs 8/12); approved v2;
  rolled back to v1.
- Not checked: the gate and suggestions on real POs (the golden corpus truth files are still drafts and the real
  profiles have no approved versions in a production database yet).

Deliberately not in Phase 5: suggestions for date formats, column boundaries, row keywords and pack overrides
(§17.3; they need more correction data to infer safely; the editor covers them), teaching table columns by
clicking, LLM-drafted suggestions (Phase 6), roles (who may approve; needs logins).

## 4f. Phase 6 — LLM features (detailed, 2026-12-03)

Goal (§24): a new customer can be onboarded from samples within the target time (§2: under 1 hour to create and
approve a profile); fallback results never bypass review. Spec: §8.4 (bootstrapping), §10.2 (fallback), §15 (uses and
constraints), §25 rules 4 and 10. Runtime: Ollama + Qwen3 4B on CPU (step 0.9: 1–2 min per page, structure right,
values unreliable, B11/B12).

| Step | Work | Done when |
|---|---|---|
| **6.1 LLM layer (core)** | `po_core.llm`: client interface, Ollama client (loopback only, temperature 0, JSON-schema output), fake client for tests. Every answer is validated against its schema (invalid = rejected). Document text goes in delimited, untrusted blocks of bounded size (one page / at most N rows). **Evidence check:** every text value the LLM returns must occur in the document's words, otherwise it is dropped and reported (never invented). Off by default: `PO_LLM_ENGINE=none` | unit tests with the fake client: schema rejection, invented values dropped, injection text inert |
| **6.2 Fallback proposals (§10.2)** | When rules fail (table not found, required header field missing, no lines) the reviewer can ask for an LLM proposal for one page. The worker runs it (one heavy job at a time, ADR-005). The proposal is reconciled against deterministic signals (printed total, printed line count, rows the parser saw). Applying it records LLM-sourced corrections: the LLM supplies **document text only**; the profile's normal rules normalize it. Every LLM-sourced value carries a warning, and any reconciliation disagreement is a blocking issue until a reviewer checks it | apply → revision with LLM issues; cannot approve while disagreement is open |
| **6.3 Bootstrapping (§8.4)** | Admin uploads 2–5 samples for a customer. Deterministic table detection plus the LLM propose: header row and column mapping, header labels, layout; date formats are inferred deterministically from the sample dates (only formats that read every sample); candidate dictionaries come from the values seen and are **unconfirmed**. Every proposed text is checked against the samples. Result: a new **draft** profile version (assumptions listed in its notes); the samples are processed in test mode with it | synthetic customer: draft profile reads the sample correctly in test mode; timing on real POs |
| **6.4 Explanations (§15.1)** | "Explain" on an issue: the LLM gets the issue (code, message, evidence, the cells involved), not the whole document, and returns a short plain-language explanation, labelled as LLM-written | explanation stored and shown, labelled |
| **6.5 UI** | Review screen: ask for an LLM proposal, see it next to the document with evidence and reconciliation, apply header and/or lines; explain buttons. Customer page: bootstrap from samples, job status | browser check |
| **6.6 README refresh** | Update `README.md` to the latest build: tech stack with versions, build status per phase, the 6 text-reading/OCR methods from step 0.9 and which ones the app uses, new settings (`PO_LLM_*`). Repeat at the end of every phase | README matches the code and settings (done 2026-12-03) |

**Status (2026-12-04):** steps 6.1–6.6 built.
- `po_core.llm`: client (Ollama, loopback only, schema-validated JSON; fake client for tests), evidence check,
  fallback proposals with reconciliation, profile bootstrapping, issue explanations; 8 tests (schema rejection,
  invented values dropped, injection text cannot close the untrusted block, wrong layout overruled by printed totals).
- Migration 0006, `po_server.llm_store` (jobs run by the worker after document tasks, apply-proposal as LLM-sourced
  corrections, bootstrap samples), endpoints `/documents/:id/llm-proposal`, `/llm-jobs`, `/llm-jobs/:id/apply`,
  `/documents/:id/explain-issue`, `/customers/:code/bootstrap-samples`, `/customers/:code/bootstrap`; 5 tests.
- UI: LLM proposal panel and Explain buttons in the review screen; "Draft a profile from samples" on the customer page;
  LLM-sourced cells and corrections labelled.
- Real model (Qwen3 4B, CPU), synthetic PO: proposal 25 s, explanation 14 s, bootstrap ~30 s. The model garbled one
  line's code ("TC-10:00") in repeated runs; the evidence check dropped it and the proposal was marked as
  disagreeing. Bootstrapping needed a smaller column vocabulary, label position and layout decided by code (the model
  had chosen a wrong layout and label positions), and trimming values the model copied into labels ("DATE
  2026-12-01" -> "DATE"). After that the draft read both samples (labels, date format, separators, 3 lines matching
  the printed totals); the remaining blocking issue is the missing default unit, a §27 decision left to a person.
- Browser check (headless Edge, synthetic PO, real model): asked for a proposal (32 s), applied its lines (the
  garbled code left line 2 without a product code, so approval stayed blocked), explained an issue (9–22 s), drafted
  a profile from two uploaded samples (15–23 s). Found and fixed: the proposal panel started collapsed so the Ask
  button was hidden; the "applied" note did not refresh; new lines showed an empty "was" value.
- Real PO (GLOBEX-1 only): 111 s; the proposed lines did not add up to the printed total, so applying them would
  block approval. Other real POs were not run (the model server stopped during the run, and the rerun was cancelled).

Deliberately not in Phase 6: LLM-drafted suggestions from correction history (§15.1 #4; deterministic suggestions exist
since Phase 5), OCR + LLM for scanned samples beyond what the parser already gives, the chat workbench (later).

## 4g. Phase 7 — Hardening (detailed, 2026-12-04)

Goal (§24): the MVP Definition of Done (§26) is met, or every item that is not met is disclosed with its reason.
Spec: §20 (security and threat model), §23.4–23.5 (integration and acceptance tests), §4 (deployment, performance
budget), §26.

| Step | Work | Done when |
|---|---|---|
| **7.1 Security review** | Walk the §20 threat model item by item (malicious PDFs, injection, oversized uploads, local access, leakage, unapproved changes, unapproved export, runaway tasks, corruption) against the code; fix gaps. Known gaps: profile regexes have a length limit but no protection against catastrophic backtracking (Python `re` has no timeout) → static rejection of risky patterns (nested quantifiers, backreferences) plus a cap on the text a regex runs on; image decompression bombs (Pillow pixel limit); log review (no document text). Written up in `docs/SECURITY.md` | every threat has a control and a test or a stated residual risk |
| **7.2 Prompt-injection tests** | A synthetic PO full of injection text (instructions in the PO number, descriptions, labels, attempts to close the untrusted block, "approve this order", fake JSON) run through the deterministic pipeline, fallback, explanation and bootstrapping: with the fake model in CI, and once with the real model (recorded) | §23.5 #16 shown; tests documented |
| **7.3 Limits and timeouts** | One table of every limit (upload size, pages, rows, regex, task timeout, LLM timeout, corrections per batch, export size, samples) with its setting and default; add the missing ones | table in SECURITY.md; tests for new limits |
| **7.4 Backup, restore, retention** | `po-server backup <dir>`: SQLite online backup + stored documents, exports, profiles, templates, with a manifest of SHA-256 hashes. `po-server restore <dir>`: into an empty data directory only, verifying every hash, then migrating. Retention (§27 #13 is open): a `PO_RETENTION_DAYS` setting, off by default, and `po-server purge --dry-run` listing what would be removed; approved orders and the audit log are never purged automatically | backup → wipe → restore round trip test; app works after restore |
| **7.5 Offline test** | Automated test: upload → process → correct → approve → export with every non-loopback connection blocked in the server and worker processes; manual checklist for a run with the network adapter disabled | test passes; checklist in the install guide |
| **7.6 Acceptance run** | Script the §23.5 acceptance tests on synthetic data where possible; a table mapping each of the 16 to its test, evidence or the reason it is not met | table in `docs/reports/phase-7-acceptance.md` |
| **7.7 Guides and DoD** | Installation guide (user-level, no admin rights), user guide (reviewer, profile/master-data administrator), troubleshooting, known limitations; §26 checklist with an honest status per item | docs written; README links them |

Cannot be completed without business input (recorded as not met if still open): golden-corpus accuracy per customer
against the §2.2 targets (needs verified truth files), a real scanned PO (§23.5 #4), roles and who may override
(§27 #11, needs logins), the §27 decisions in general.

**Status (2026-12-04):** steps 7.1–7.7 built (ADR-012).

- 7.1: `docs/SECURITY.md`. Gaps fixed: static regex safety check + 2,000-character regex input cap; 60 M pixel render
  cap and image-bomb refusal; document libraries kept at WARNING and a path-only access log (a test found pdfminer
  logging document text at DEBUG and the upload file name in uvicorn's access log); `PO_LLM_TIMEOUT_S` wired as the
  hard cap per call.
- 7.2: `core/tests/test_injection.py` (6 tests). It found that a number printed inside injected text passed the
  evidence check; line values must now be on the line's row (ADR-012 #3). Real model (Qwen3 4B) on the synthetic
  injection PO: correct values, no disagreements, explanation did not follow the injection.
- 7.3: limits table in SECURITY.md §3.
- 7.4: `po-server backup | verify-backup | restore | retention-report` (`server/src/po_server/backup.py`); the plan's
  `purge --dry-run` became a report-only command (ADR-012 #7).
- 7.5: `test_full_flow_offline`; manual checklist in `docs/INSTALL.md` §5 (not yet run on the target PC).
- 7.6: `docs/reports/phase-7-acceptance.md`; new `core/tests/test_multipage.py` for §23.5 #5 (the synthetic PO
  generator now writes multi-page POs). #3 partly met (layouts B/C), #4 partly met (no real scan).
- 7.7: `docs/INSTALL.md` (install, settings, offline checklist, backup, troubleshooting), `docs/USER_GUIDE.md`,
  `docs/DOD.md` (§26 status and known limitations); README updated (step 6.6).

## 5. Phases 1–7 (outline; detailed plan written at the start of each phase)

| Phase | Scope (§24) | Key planning notes |
|---|---|---|
| **1 Foundation** | Backend, frontend shell, SQLite + migrations, task queue, logging, settings, health, localhost binding; wrap Phase 0 pipeline | FastAPI (ADR-001). SQLite queue (no Redis). One heavy job at a time (§4). ER diagram + migration tool chosen here |
| **2 Profiles & master data** | Profile CRUD + lifecycle, schema validation, dictionaries/policies editors, table config, UOM registry, product import, pack hierarchy, overrides, audit | Versioning/immutability enforced in the backend. Effective-dated pack levels |
| **3 Review & approval** | PDF viewer, header panel, line grid, reconciliation banner, evidence highlight, edit, bulk correction, approval + conversion snapshot | Spike grid libraries early (license matters: AG Grid Community vs Glide vs TanStack Table). pdf.js for rendering + bbox overlay |
| **4 Export** | Templates, output/rounding policies, XLSX/CSV/JSON, export log | Leading zeros as text, real XLSX date cells, watermark for test-mode exports |
| **5 Learning & regression** | Corrections → suggestions, teach-by-click, regression runs, version diff, rollback | Regression runner reuses `po score` from 0.8 |
| **6 LLM features** | Bootstrapping, fallback + reconciliation, issue explanations | Chunked prompts, strict schema output, injection tests from day one |
| **7 Hardening** | Security review, injection tests, limits/timeouts, backup/restore, offline test, install + user guides | Run against the §26 Definition of Done checklist |

## 6. Plan-level risks

| Risk | Mitigation |
|---|---|
| Corpus or master data arrives late | Steps 0.3–0.5 run on synthetic data; layout work uses Globex alone at first |
| OCR quality on scanned tables is insufficient on CPU | Benchmark early (0.9); arithmetic checks catch errors; scanned-heavy customers may need a scanning-quality guideline |
| Python/OCR wheel incompatibility on 3.14 | ADR-002: pin 3.12/3.13 |
| Real POs leak into git | `.gitignore` before the first commit; corpus outside committed tree |
| Grid/viewer complexity in Phase 3 underestimated | Prototype the grid + bbox highlight as a small spike during Phase 1 |
