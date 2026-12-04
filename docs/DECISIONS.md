# Decision Log

Records architectural decisions and every deviation from [BLUEPRINT_v0.2.md](BLUEPRINT_v0.2.md) (§25.20).
Status: `proposed` → `accepted` / `rejected` / `superseded`.

---

## ADR-001 — Single home for the deterministic domain core

**Status:** accepted 2026-12-02 (option B). Deviation from §5: backend is Python/FastAPI, not Bun/Node + TS. Frontend stays React + Vite + TS.

**Context.** §5 puts the backend in Bun/Node + TypeScript and the document worker in Python. Phase 0 builds the whole pipeline in Python: extraction, normalization, UOM conversion and validation. Validation and conversion also run again after every reviewer edit in the line grid (§12.8, §16). If the backend is TypeScript, that logic would have to be written twice (with a risk of drift), or every edit would have to call the Python process.

**Options.**
- **A — Spec as written:** TS backend (API, queue, persistence) + Python worker service. The backend calls the worker over localhost HTTP for processing *and* for recompute/validate after edits. Two runtimes, one copy of the domain logic.
- **B — Python backend (FastAPI) + React/TS frontend:** one backend language. The domain core is imported directly, `decimal`/`fractions` are native, and there is one process to install. This deviates from §5.
- **C — Duplicate the logic in TS:** rejected. Two implementations of validation would drift and invite critical escapes.

**Recommendation.** B. Throughput is only ~20 POs/day, so the TS backend has no performance advantage. Appendix B.2 already leans towards Python for later automation workers.

**Decision:** B. The Python FastAPI backend imports `po_core` directly, and the React/TS frontend talks to it over `/api/v1`.

---

## ADR-003 — Evaluate OpenDataLoader PDF and LiteParse / OCRia-nano-1

**Status:** proposed (2026-12-02). Candidates for the step 0.9 benchmark, not yet adopted.

**Verified facts (web, 2026-12-02; re-check before adoption).**

| | OpenDataLoader PDF | LiteParse | OCRia-nano-1 |
|---|---|---|---|
| Source | github.com/opendataloader-project/opendataloader-pdf | LlamaIndex, open source | LlamaIndex; named in the LiteParse docs as one of its OCR engines |
| License | Apache-2.0 from v2.0 (MPL-2.0 before) | "Open source": exact license **not yet confirmed** | Open weights on Hugging Face under a **"modified OpenRAIL"** license (use-based restrictions, not OSI). **Needs legal review** |
| Runtime | **Java 11+** (this PC has Java 8, so a per-user JDK is needed). Python 3.11+ wrapper `opendataloader-pdf` | Rust core; npm / pip / cargo / WASM | Model weights; size and CPU/RAM needs **unknown**. Hugging Face model card **not located yet** |
| Local / offline | Yes ("100% local"). Hybrid mode runs a local server (port 5002) | Yes: no cloud, no LLM, no API keys (unless an external OCR server is configured) | Runs inside LiteParse locally (to verify) |
| Positions | **Element-level** bboxes + page number. Word-level not stated | **Line-level** bboxes. Word-level not stated | Via LiteParse |
| Tables | Local mode is rule-based, bordered tables (benchmark 0.489). Borderless/complex tables need hybrid AI mode (0.928) | Markdown tables; flags table-heavy pages | — |
| OCR | Hybrid mode only: EasyOCR (default), RapidOCR, Tesseract, … | Optional: OCRia-nano-1, built-in Tesseract, or your own OCR server | It *is* the OCR |
| Windows | Not stated | Not stated | Not stated |
| Security | Filters hidden text (transparent / zero-size fonts, off-page content): useful against prompt injection | — | — |

Not to be confused with **OCRia-1 / OCRia-1.5**: these are 4B/2B VLMs offered in LlamaParse (cloud) or as a customer deployment. They are too large for this CPU-only laptop and not offline by default.

**Fit with this design.**
- §10.1 needs **word-level** boxes for column assignment and cell provenance (§7.4). Neither tool documents word-level output. If they only give line or element boxes, they can't replace the pdfplumber adapter for line tables. They could still serve as (a) the OCR path for scanned pages, or (b) an independent table-structure cross-check.
- Both are behind adapters (§6.2), so adopting one needs no change to business logic.

**Acceptance criteria (benchmark 0.9).** On the same corpus, including at least one scanned PO:
1. Word-level boxes are available (or line boxes that split exactly at table borders).
2. Line-table cell accuracy is at least that of pdfplumber on native PDFs and at least that of Tesseract/RapidOCR on scans.
3. It runs on this Windows 11 laptop, offline, without admin rights, within the §4 memory budget.
4. The license is acceptable after review (OCRia-nano-1's OpenRAIL terms in particular).

**Update 2026-12-02 (installed and smoke-tested; see DEVELOPMENT_PLAN "0.9 smoke test").**
- Installed versions: opendataloader-pdf 2.5.24 (Apache-2.0), liteparse 2.21.5 (**Apache-2.0**, confirmed from package metadata), OCRia-nano-1 `ocria-nano@1.0.0` (47.8 MB ONNX, CPU). Per-user Temurin JRE 21; no admin needed.
- Criterion 1 is partly answered. LiteParse has `emit_word_boxes=True`, which gives word boxes (156 on the test page). OpenDataLoader JSON has element/table-cell boxes, not word boxes.
- Criterion 3 is partly answered: both run on this laptop without admin rights. OpenDataLoader hybrid binds `0.0.0.0` by default, so it **must** be started with `--host 127.0.0.1`. Offline operation with the network disabled is not tested yet.
- **Criterion 4, OCRia-nano-1: fails for production as things stand.** The installed LICENSE (Attachment A §2) prohibits use by an organisation with more than USD 2M revenue or funding, except personal use or "Research Purposes". Those include benchmarking (§1(n)(ii)) but exclude use "in a production workflow … for Your business operations". **Benchmark use: OK. Production use: needs a commercial licence from LlamaIndex plus legal sign-off.** LiteParse itself (Apache-2.0) with its Tesseract backend has no such restriction.

**Decision (2026-12-02, after the step 0.9 benchmark; see `docs/reports/phase-0-benchmarks.md`): reject both for the extraction path.**
- OpenDataLoader: no word boxes (criterion 1 fails). On native PDFs pdfplumber already gives 100% with word boxes; on
  office-quality synthetic scans hybrid mode found 76% of tokens against RapidOCR's 95%, at 25–48 s per page.
  May be reconsidered later only as a table-region hint for profile bootstrapping.
- LiteParse + OCRia-nano-1: word boxes yes, but 17/32 lines on clean scans and 8/32 on office quality (criterion 2
  fails), no deskew, and the model licence fails criterion 4 for production. LiteParse + Tesseract: no better than
  Tesseract alone.
- Caveat: synthetic scans and draft truth only. If a real scanned PO changes the ranking, reopen this ADR.

---

## ADR-004: OCR engine for scanned pages

**Status:** proposed (2026-12-02). Needs a real scanned PO before it is accepted.

**Proposal.** Use **RapidOCR 3.10** (Apache-2.0; ONNX models ship in the wheel; runs offline on CPU) behind
`po_core.documents.ocr.OcrParser`: native text layer first, OCR only pages that need it, 300 dpi render,
projection-profile deskew, OCR words carry `source="ocr"` and no confidence (engine scores are not calibrated, §13.4).

**Why.** On 5 POs × 4 synthetic scan qualities it was the only engine whose words the table extractor could use:
32/32 lines fully correct on clean scans, 31/32 on office-quality and 1° skewed scans, ~15 s/page, ~0.9 GB RAM.
Tesseract (psm 6/11), docTR and LiteParse lost rows or columns (0–17/32 lines).

**Conditions.**
1. For OCR-sourced pages, a skipped or failed SKU master check is blocking (benchmark finding B3: an I→1 misread passed every arithmetic check). **Done 2026-12-03:** profile policy `ocrSkuMaster` (default `block`), issue `OCR_SKU_NOT_VERIFIED`.
2. An intake image-quality gate rejects very poor scans (finding B4), calibrated on real scans.
3. numpy, rapidocr and onnxruntime go into an optional `ocr` extra of `core/`, recorded in `LICENSES.md`.

4. The worker runs OCR and LLM jobs one at a time (report §8: together they save ~12% time and exhaust RAM on this laptop).

Tesseract remains a documented fallback. docTR is not adopted.

---

## ADR-002 — Python version for the worker/core

**Status:** proposed

**Context.** Only Python 3.14 is installed. Some OCR stacks (PaddlePaddle, PyTorch for docTR) may not yet ship wheels for 3.14. This must be verified, not assumed.

**Proposal.** In Phase 0 step 0.1, check wheel availability for the shortlisted packages on 3.14. If any are missing, install Python 3.12 or 3.13 user-level (no admin needed) and pin it in `pyproject.toml`.

**Verification (2026-12-02).** On Python 3.14 the following have binary wheels: pydantic, jsonschema, pdfplumber, pytest, ruff, torch, python-doctr, paddleocr, pytesseract, onnxruntime, rapidocr. **paddlepaddle has no 3.14 wheel.**

**Decision:** accepted, staying on Python 3.14 (`.venv` at repo root). In the OCR benchmark (step 0.9), PaddleOCR-native is replaced by **RapidOCR**, which runs PaddleOCR models on ONNX Runtime. If native PaddlePaddle later proves necessary, it gets an isolated 3.12/3.13 environment behind `OCRAdapter`.

## ADR-005: Persistence, migrations and task queue (Phase 1)

**Status:** accepted (2026-12-03).

**Decision.**
- **Database:** SQLite through Python's standard `sqlite3` module, no ORM. WAL mode, foreign keys on.
- **Migrations:** numbered plain-SQL files (`server/src/po_server/migrations/NNNN_name.sql`), applied in order,
  each in its own transaction, recorded in `schema_migrations`. Forward-only; a fix is a new migration.
  Backup before migrating is a Phase 7 item.
- **Queue:** a `processing_tasks` table. One worker *process* claims one task at a time (atomic
  `UPDATE … RETURNING`), so OCR and LLM never run together (benchmark B16/B17, §4). The server supervises it:
  per-task timeout, crash detection, restart.
- **Results:** every processing run creates a new `extractions` row; nothing is updated in place. Order lines are
  rows (§25 rule 1), with key columns for querying and the full cells (raw, normalized, rule, problems, provenance)
  as JSON. Quantities are stored as decimal *text*, never REAL (§25 rule 5).
- **Storage:** originals content-addressed by SHA-256 under `data/documents/`, marked read-only; the uploaded
  file name is metadata only and never used in a path.

**Why.** SQLite is single-user and local (§4, Mode A). Plain SQL keeps the schema reviewable and adds no
dependency; SQLAlchemy + Alembic would add two packages for little benefit at this size. A separate worker
process isolates crashes in native PDF/OCR code (see B9) and can be killed on timeout, which a thread cannot.

**Revisit if** multiple workstations share data, or the schema outgrows hand-written SQL.

---

## ADR-006: PDF viewer and review grid for Phase 3 (step 1.7 spike)

**Status:** proposed (2026-12-03). Confirm when Phase 3 starts.

**Proposal.** **pdf.js** (`pdfjs-dist` 6.5, Apache-2.0) renders the original page; the evidence box is drawn from a
cell's provenance bbox. **TanStack Table** v9 (MIT, headless) drives the header/line grid.

**Spike result** (`web/src/Review.tsx`, route `#/documents/<id>/review/<key>`; read-only).
- On 3 real POs from different customers (GLOBEX, CMED, SKCL) the box lands exactly on the source text: pdfplumber
  bboxes are PDF points with a top-left origin, and `points × (canvas CSS width / page width)` maps them to the canvas.
- pdf.js runs under the app's strict CSP (no `unsafe-eval`, worker loaded from `'self'`). pdf.js 6 no longer has an
  eval code path; PDF scripting stays off (its sandbox bundle is not loaded).
- Clicking a value shows raw, normalized value, rule, source, box and problems; deep links pre-select a value, so an
  issue can link straight to its evidence.

**Why these.**
- *Grid:* AG Grid Community is MIT, but range selection, fill handle and clipboard, which §16.3 bulk correction would
  want, are AG Grid **Enterprise** (commercial). Glide Data Grid supports React only up to 18 (this app uses 19).
  TanStack Table has no paid tier, and v9 includes a `cellSelectionFeature` for range selection. PO grids are small
  (tens of lines), so its lack of built-in virtualisation does not matter.
- *Viewer:* pdf.js is the de-facto open-source renderer, already a §5 candidate, and works offline.

**Open points for Phase 3.**
1. Rotated pages and CropBox offsets are not tested yet (all corpus POs are portrait, unrotated).
2. OCR pages: bboxes refer to the *deskewed* image (`Page.deskew_degrees`), so the overlay must be rotated by that
   angle, or the viewer must show the deskewed image.
3. Bundle size: about 0.7 MB JS + 1.3 MB pdf.js worker. Load the review route lazily.
4. TanStack Table v9 is a new major version (API changed from v8). Pin it, and keep grid code in one module.
5. Testing: headless Edge's `--virtual-time-budget` never lets the pdf.js worker finish, so browser checks must wait in
   real time (the spike used a small DevTools-protocol script).

---


## ADR-007: Profile lifecycle and master data versions (Phase 2)

**Status:** decided 2026-12-03 for the single-workstation mode (§4 Mode A). Revisit when logins arrive (Mode B).

**Profiles (§8.1).**
1. The `customer_profiles.status` column is the authoritative lifecycle status. The `status` written inside a
   profile JSON file is ignored: the worker replaces it with the column value before processing. Reason: the JSON is
   immutable once approved, but its status still has to change (approved → retired).
2. Importing profile files from `profiles/` always creates **draft** versions, even if the file says `approved`.
   Approval happens only in the app, where it is audited. *Deviation from Phase 1*, where the file's status was used.
3. Production uploads use the customer's **active** approved version (`customers.active_profile_id`); with none,
   the upload is refused (409) instead of producing a `PROFILE_NOT_APPROVED` exception. Test-mode uploads may pick any
   version that is not retired (default: the newest).
4. Editing is allowed on `draft` and `testing` versions; editing a `testing` version returns it to `draft`, because
   earlier test results no longer apply. The app assigns version numbers.
5. **Rollback** re-activates an earlier version that was approved before (its status goes from retired back to
   approved; content is untouched; the currently active version is retired). It does not copy the content into a new
   version number, so "which version processed this order" stays a single id.
6. **Not implemented yet** (spec deviations, recorded per §25.20):
   - §8.1/§23.3 regression gate before approval: Phase 5. Every approval writes `regression: "not run (Phase 5)"`
     in its audit event.
   - Separation of duties (author ≠ approver): needs logins. The actor is the OS user.

**Master data (§12, §14).**
1. Each import is a new `master_versions` row: `draft` when it has no errors (rows stored), `invalid` when it has
   errors (only the problem list is stored; it can never be activated). One version is `active`; activating another
   retires it. Rows are never edited.
2. Format: the synthetic v1 layout in `docs/MASTER_DATA_FORMAT.md` (no real master file has been received yet).
   Factors are exact decimals stored as text; non-integer floats from Excel are refused.
3. Customer pack overrides (§12.3) are drafts until approved. They are checked against the active master when created
   and again when approved, and refused if they make conversions inconsistent. Approving one retires any earlier
   approved override for the same customer, item and UOM pair.
4. The worker builds `MasterData` from the active version plus approved overrides and rebuilds it only when either
   changes. Each extraction records `master_version_id` and the override ids used. `PO_MASTER_PATH` (a JSON file)
   remains as a fallback only when no version is active.

## ADR-008: Review, corrections and approval (Phase 3)

**Status:** decided 2026-12-03.

1. **Corrections are replayed, not stored values.** Each batch of corrections is recorded (`corrections`) and the
   order is rebuilt from the root extraction's raw output plus all corrections, by the same deterministic code, with
   the root's profile version and master data version + override ids. The result is a new immutable `review`
   extraction. So derived values (SKU key, base quantity, conversions) always recompute (§12.8), validation always
   reruns, and the history shows every revision. Reprocessing starts a new root; earlier corrections stay in the
   history but do not carry over (the raw extraction they referred to may differ).
2. **Canonical manual input.** Reviewers type numbers as `1234.5` and dates as `YYYY-MM-DD`, whatever the customer's
   document format; dictionary fields take a dictionary key or one of its values, UOMs also a registry code. Anything
   else is a blocking `MANUAL_VALUE_INVALID` problem. Reason: one unambiguous input form, so nothing is guessed (§25
   rule 8); the document's own format (e.g. `1,300` vs `1.300`) is for reading documents, not for people typing.
3. **Acknowledging reading problems.** Issues about how the document was read (`ROWS_AFTER_TOTAL`, `UNKNOWN_ROW`,
   `TABLE_COMMENT_ROW`, `WORD_CROSSES_COLUMN`, `TOTAL_ROW_NOT_FOUND`, `SIZE_ATTRIBUTE_UNCONFIRMED`) are copied into every
   revision, so no cell edit can clear them. A reviewer who has checked the document (and added or corrected lines if
   needed) acknowledges the issue with a reason; it stays visible as non-blocking info naming who and why. Business
   checks (arithmetic, totals, SKU, policies) and unread pages cannot be acknowledged. *Interpretation of §16.6*
   ("while any blocking issue is open"): an acknowledged reading problem counts as resolved, not open.
4. **Override (§16.6).** There are no roles yet, so "a reviewer with override rights" is one setting,
   `PO_ALLOW_BLOCKING_OVERRIDE` (default **off**). When on, approval with open blocking issues needs a reason; the
   overridden issues are stored with the decision. `PROFILE_NOT_APPROVED` can never be overridden. Test-mode results
   can never be approved.
5. **Approval** stores a decision with the §12.6 snapshot (profile version and hash, master version and hash, the
   override rows used, and per line: SKU, ordered quantity/UOM, base quantity/UOM, full conversion trace). Approved and
   rejected documents are immutable (status checks + trigger); rejection needs a reason.
6. **Not in Phase 3:** split/merge rows (add + delete + edit cover it), sort/filter/group, teach-by-clicking and
   dictionary suggestions (Phase 5), reopening an approved order as a new record version (after Phase 4 export).
   Rebuilding loads master data per request (fine for the synthetic master; cache it when a real master is loaded).

**Golden corpus result (2026-12-03, reviewer simulated from the draft truth files).** 2 of 5 real POs reach approval
by review alone (GJSP-1 clean; GLOBEX-2 after acknowledging rows below the total, which the truth file confirms
are not order lines). The other 3 are correctly refused and need a business answer, not a review fix:
GLOBEX-1 (`/101P` UOM text, unlabelled in the truth file too), CMED-1 (printed amounts are 1/10 of quantity ×
price on every line: price basis?), SKCL-1 (printed package total 1820, lines sum to 1900).

## ADR-009: Export templates and exports (Phase 4)

**Status:** decided 2026-12-03.

1. **Templates are declarative JSON** (`po_core.export`, JSON Schema at `GET /api/v1/export-templates/schema`):
   format (`csv`, `xlsx`, `json`), one row per order line with header fields repeated, columns in order with their
   headings. A column is a `field` from a fixed list of sources (header, line and approval metadata, §18.2), a
   `constant`, or a `quantity`. Date formats come from a fixed list too; nothing in a template reaches `strftime`,
   `eval` or a formula (§25 rule 6). Adding a destination is a new template, not code (§18.1).
2. **Quantity columns always write two columns, quantity and UOM** (§25 rule 2), with the §12.7 output policy
   (`asOrdered`, `fixed`, `base`, `largestWhole`) and §12.8 rounding policy already in `po_core.uom.output`. A
   policy that gives several pack levels ("5 CTN + 3 BOX100") needs `mixedQuantities: splitRows`: one row per part,
   same line data. *Interpretation:* §12.7 lists "mixed" as an output but no file layout; rows per part keep every
   quantity a number with its own UOM, so the receiving system never parses text.
3. **Decimal places never round.** A value needing more places than the column allows fails the export; rounding is
   only the rounding policy's job (§12.8).
4. **All or nothing.** If any line cannot be expressed (non-whole conversion with rounding `reject`, no pack level,
   no master data for a converting policy), the export fails with HTTP 422 and the full problem list (document,
   line, column, code); no file and no log entry are written.
5. **Conversion uses the master data recorded with the order** (the extraction's master version and override ids,
   the same ones in the §12.6 approval snapshot), with every pack level treated as active (as at extraction). A later
   master data version never changes what an approved order exports.
6. **Approved only by default (§18.3).** The filter (customer, approval date range) only selects approved,
   non-test-mode orders. A *test export* (`include_unapproved`) needs the documents listed explicitly and a reason;
   every row gets a `WATERMARK` column "TEST EXPORT - NOT APPROVED", the XLSX sheet is named "TEST - NOT APPROVED",
   the JSON has a `watermark` field, the file name ends `_TEST`. Rejected orders are never exported.
7. **Log and files.** Every export is logged (`exports`: template version, filter, document and extraction ids, row
   count, file hash and size, user, time, reason) and audited; the log is append-only by trigger. Files are written
   once under `data/exports/` and set read-only.
8. **Template versions** are immutable (trigger on content). Saving new content creates the next version of that name
   and retires the earlier ones; only active templates can be used. `export-templates/*.json` are imported on start
   (content already stored is skipped). The two files there are synthetic examples (`erp-order-lines` CSV in base
   units; `warehouse-packs` XLSX in largest whole packs).
9. **Writers.** CSV: UTF-8 with BOM, configurable delimiter, text starting with `= + - @` tab or CR gets a leading
   apostrophe (spreadsheet formula injection; PO text is untrusted, §25 rule 10). XLSX (openpyxl, already a
   dependency): codes are text cells (leading zeros kept, a value starting with `=` is stored as text, never a
   formula), dates are real date cells, quantities numeric with a fixed-decimal number format, header row frozen.
   JSON: decimals as strings so nothing becomes a float.

**Deviations and gaps (§25.20).**
- §18.1 lists the filter as template content; here the template defines the layout and the filter is chosen per
  export (approved only is not a template option: it is always enforced, §18.3).
- §12.7 precedence (template → customer → product type → global) is only the template level: each quantity column
  states its policy. Customer and product defaults need settings that do not exist yet.
- CSV cannot make Excel keep leading zeros when the file is opened by double-click (Excel guesses types); use the
  XLSX format or Excel's import dialog for such destinations.
- Not built: one row per order, scheduled or pushed exports (files are downloaded), retention (§27 #13), and a
  real ERP or warehouse layout (§27: still a business decision).

## ADR-010: Learning loop and regression gate (Phase 5)

**Status:** decided 2026-12-03.

1. **Regression corpus (§23.1).** Per customer, a stored document plus ground truth in the existing truth-file
   format (`po_core.scoring`). An **approved order can be its own ground truth**: the reviewer checked and approved
   every value, so the truth is marked `verified` and names the approver. *Interpretation:* §23.1 asks for
   hand-labelled truth; an approved order is hand-checked, and a truth file can still be imported instead (e.g. the
   golden corpus drafts, which stay `draft`). Entries are immutable; retiring and adding is how the corpus changes.
2. **Regression runs (§23.3).** The worker parses each corpus document once and extracts it with the candidate
   version and with the customer's active approved version (baseline), with the same active master data and test
   mode (so the profile status does not change the result). Both are scored; a field right with the baseline and
   wrong with the candidate is a **regression**, the reverse an improvement; more unexpected lines is a regression.
   A run records the exact content hash and the exact corpus entries; editing the profile or changing the corpus
   makes earlier runs out of date.
3. **Gate (§8.1).** Approving a profile version needs a finished run of exactly its content on the current corpus,
   with no document errors and **every regression explained** (reason, who, when). *Interpretation:* "no unexplained
   regressions" means a person states why each one is acceptable; nothing is accepted silently. A customer with no
   corpus yet can approve (the first version of a new customer has nothing to compare with); the approval records
   "no regression corpus". The gate does not check the master data version (a master data change is its own
   approval, ADR-007).
4. **Suggestions (§17).** Built: dictionary entries (colour, size, UOM) from corrections on **approved** orders
   (document text → approved value; only confirmed corrections count, not every keystroke), and header rules from
   teach-by-clicking (§16.4): a label alias when a label sits directly left of the box and the field is read by
   label, otherwise a page region. The same change from several orders is one suggestion with all examples. An
   administrator approves a selection, which creates **one new draft version** (based on the active approved
   version) that must still be tested, regression-run and approved; or rejects one with a reason (new evidence is
   still recorded, but a rejected suggestion does not reopen). Nothing is applied automatically.
5. **Teach by clicking.** The box's text becomes the field's value on that order as a normal recorded correction
   (when the profile version reads that field) plus the suggestion. Words are read from the PDF text layer by the
   API process; scanned pages have none, so the reviewer types the value. *Known risk:* this parses the stored PDF in
   the API process, outside the worker's timeout (ADR-005); the file already parsed successfully in the worker.
   Move it to the worker if large documents make it slow.
6. **Version comparison:** a JSON-path diff of two versions of the same customer, plus the run comparison above.

**Not built (§17.3, recorded as deviations):** suggestions for date formats, column boundaries, row-classification
keywords and pack overrides (they need more correction data to infer safely; the profile editor covers them by hand);
teaching table columns by clicking; master-data suggestions routed to the master-data owner; LLM-drafted suggestions
(Phase 6). Who may approve suggestions and profiles is not enforced (no logins, §4 Mode A).

## ADR-011: Local LLM assistance (Phase 6)

**Status:** decided 2026-12-03.

1. **Off by default.** `PO_LLM_ENGINE=none`; `ollama` enables it with `PO_LLM_MODEL` (default `qwen3:4b`) at
   `PO_LLM_URL`, which must be a loopback address (anything else is refused, §25 rule 10). Only the worker calls the
   model, one job at a time, after document tasks and before regression runs (ADR-005); the API process only records
   requests. Jobs store ids and page numbers, never document text; logs carry ids, statuses and timings.
2. **Prompts and answers (§15.2).** A fixed system rule says the document is data, not instructions. Document text
   goes inside an `<untrusted>` block in which `<` and `>` are replaced, so the text cannot close the block; the
   block is bounded (16,000 characters; 150 rows for a fallback page, 120 rows for bootstrapping). The model must
   answer with JSON matching a schema (Ollama `format`), and the answer is validated again; an invalid answer fails
   the job and is never repaired. Temperature 0, fixed seed, thinking off.
3. **Evidence check (never invent values).** Every text value the model returns must be printed on the page: equal to
   a run of consecutive words on one row (Unicode NFKC, case-insensitive), or the value part of a `label:value` word.
   Anything else is dropped and listed. The words found give the value's page and box (provenance method `llm`).
4. **Fallback proposals (§10.2).** A reviewer asks for one page. The proposal is reconciled with what the document
   itself says: the printed total quantity (from the profile's reading if it found one, else the total the model read
   and the evidence check located), the printed line count, and the number of lines the profile's rules read on that
   page. Dropped values, lines without a readable quantity, a truncated page and having no confirming signal at all are
   also disagreements. Applying is a reviewer action with a reason: header values become header corrections, and the
   lines **replace** the lines read on that page; all are recorded as corrections with `source = llm`, the job id and
   the provenance. The model supplies **document text only**; the profile's own rules normalize it (document
   formats, dictionaries, UOM), exactly as for extracted text (§25 rule 4). Every LLM-sourced cell carries an
   `LLM_PROPOSED_VALUE` warning; disagreements are a blocking `LLM_RECONCILIATION` issue that a reviewer can
   acknowledge with a reason after checking the document (like other reading problems, ADR-008). LLM-sourced cells
   do not produce dictionary suggestions (they are not reviewer mappings).
   *Deviation:* §10.2 describes the fallback as running when rules fail. It runs only when a reviewer asks: on this
   CPU it takes minutes per page, and running it for every failing document would block the worker.
5. **Bootstrapping (§8.4).** An administrator uploads 2–5 sample PDFs (stored like documents, not processed) and
   starts a job. The model sees the first sample (with rows that look like table headings marked) and proposes the
   heading row, each column's meaning, the layout, size columns, the total-row label, header labels and a default
   unit. Checks: each heading must be in that row, each label and the total label printed in **every** sample, the
   default unit printed in every sample; a quantity column must be confirmed or the job fails. Value-level settings
   are decided by code: date formats from a fixed candidate list (only formats that read every sample's date; if
   several remain, the parser flags dates they read differently as ambiguous, §25 rule 8); number separators only
   when a sample shows them unambiguously; size and colour values seen become **unconfirmed** dictionary entries.
   §27 policies keep their schema defaults. The result is a new **draft** version (the job id and every assumption in
   its notes) that must be tested, regression-run and approved like any other; the samples are run with it in test
   mode (without master data, so SKU checks are not evaluated) and the results shown.
6. **Explanations (§15.1).** The model gets one issue (code, message, recommended action) and only the cells it
   involves, and returns at most four sentences and three checks. Shown labelled as LLM output; never applied.

**Not built (deviations):** LLM-drafted rule suggestions from correction history (§15.1 #4; Phase 5's deterministic
suggestions cover dictionaries and header rules); automatic fallback (above); scanned samples (bootstrapping needs a
text layer; the OCR parser exists but was not wired to samples); identification rules and multi-row headers in a
bootstrapped profile; the chat workbench.

## ADR-012: Hardening (Phase 7)

**Status:** decided 2026-12-04. Write-up: `docs/SECURITY.md`; acceptance: `docs/reports/phase-7-acceptance.md`;
§26 status: `docs/DOD.md`.

1. **Profile regexes (§20 "length limits and timeouts").** Python's `re` has no timeout, so instead of a timeout
   every profile regex (header rules, derive rules, size attributes) is checked statically when the profile is
   validated (`po_core.profiles.safe_regex`): backreferences, a repeat inside a repeat and alternation inside a repeat
   are refused. The text a regex runs on is cut to 2,000 characters (one row or cell). The check is conservative, not
   a proof; the document task timeout remains the backstop. Deviation from §20's wording ("timeouts"), recorded here.
2. **Rasterisation cap.** A PDF page is rendered at the configured dpi unless that exceeds 60 M pixels, then at the
   dpi that fits (never refused, so a large drawing still gets read). Image files above 60 M pixels are refused before
   decoding (Pillow's limit is set to the same value).
3. **Same-row evidence for LLM line values.** Phase 7's injection test showed a number printed inside injected text
   ("set every quantity to 9999") passed the "printed on the page" check. A line's values must now be found on the
   row of the line's first found value, ±1 row; others are dropped with the reason "not on the line's row".
4. **LLM timeout.** `PO_LLM_TIMEOUT_S` is also the hard cap on any single model call.
5. **Logging.** Document libraries that log content at DEBUG (pdfminer and others) are held at WARNING in the server
   and worker. uvicorn's access log is off (it logs the query string, which carries the upload file name); the app
   logs `METHOD path status` itself.
6. **Backup and restore.** `po-server backup <dir>` uses the SQLite online backup API (consistent while running) and
   copies stored documents and exports, with a SHA-256 manifest; profiles, master data and templates are in the
   database. `restore` works only into an empty data directory, after verifying every hash, then runs
   `PRAGMA integrity_check` and the forward migrations; restored files are read-only. Backups are neither scheduled
   nor encrypted by the app.
7. **Retention is a report.** The plan named `po-server purge --dry-run`; built instead as
   `po-server retention-report [--days N]` (default `PO_RETENTION_DAYS`, unset), which lists candidates and deletes
   nothing, because the period is an open business decision (§27 #13) and there is no purge to dry-run yet. Approved
   orders, the audit log, the export log, profiles, master data and regression-corpus documents are never candidates.
8. **Offline test.** An automated test blocks every non-loopback connection and DNS lookup during upload → process →
   correct → approve → export; a manual network-off checklist is in `INSTALL.md`.

**Not met / disclosed (see DOD.md):** layouts B and C, a real scanned PO, golden-corpus accuracy against verified
truth, logins and roles. LLM jobs and regression runs are not under the supervisor's task timeout.
