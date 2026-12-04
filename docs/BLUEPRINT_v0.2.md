# Local AI Workbench — PO/SO Intelligence

## Project Blueprint and AI Coding Agent Build Specification

**Status:** Draft for review
**Version:** 0.2
**Date:** 2 December 2026
**Supersedes:** v0.1 (`Local_AI_Workbench_PO_SO_RPA_Expanded_Blueprint.md`)
**Deployment target:** Windows 11, localhost / single workstation
**Primary objective:** An offline-first, customer-configurable system that extracts multi-line Purchase Orders into validated, reviewable, exportable order data, using deterministic rules first and local AI only where it adds value.

------------------------------------------------------------------------

## 0. Document Control

### 0.1 What changed from v0.1

| Area | v0.1 | v0.2 |
|---|---|---|
| Scope | PO/SO tool and general RPA platform in one spec | Split: **Product 1** (PO/SO Intelligence, this spec) and **Product 2** (Automation Platform, deferred — Appendix B) |
| Data model | One quantity / product / size per document | Three levels: document header → line items → cell provenance |
| Line tables | Not addressed | Four declared layout types, row classification, multi-page tables, unpivoting |
| Extraction order | LLM-centred mapping | **Rules first**; LLM for profile bootstrapping and fallback only |
| Quantity | Single decimal value | Quantity + UOM pair; three stored layers (as written / as ordered / base) |
| UOM conversion | Not addressed | UOM registry, per-SKU pack hierarchy, customer overrides, configurable output policies |
| Validation | Field-level | Adds row arithmetic, printed-total reconciliation, SKU master checks, pack/UOM checks |
| Master data | "Later phase" | Product master with SKU and pack hierarchy is part of MVP |
| Delivery date | Date only | Date **or** non-date delivery term (e.g. "Shortest Delivery Time"), flagged |
| Export | Fixed columns | Template-driven; one row per line; per-destination UOM and rounding policy |
| Hermes Agent | Core extraction orchestrator | Deferred to the chat workbench; not in the extraction critical path |
| First milestone | Full web app | Script-based vertical slice with hand-labelled ground truth |
| Test benchmark | None | Globex PO GX00000001 worked example (Appendix A) |

### 0.2 Reading guide for the coding agent

Sections 1–6 give context and architecture. Sections 7–15 are the functional core and must be implemented as specified. Sections 16–22 cover UI, export, security, storage and API. Sections 23–28 cover testing, phases, rules of engagement and completion. Section 27 lists open business decisions — **do not hard-code assumptions for any item listed there; make it configurable.**

------------------------------------------------------------------------

## 1. Executive Summary

Build **PO/SO Intelligence**, a self-hosted web application that turns incoming customer Purchase Orders (PDF and scanned images) into structured, validated, multi-line order records.

Each customer writes POs differently: different layouts, labels, date formats, colour and size terms, units of measure and pack conventions. The system handles this with **versioned customer profiles** — declarative configuration describing how to read that customer's documents — rather than by rewriting prompts or code per customer.

Processing is **deterministic first**. Text and word positions are taken from the PDF or OCR, profile rules locate header fields and parse line tables, and normalization, unit conversion and validation are pure rule-based code. A small local LLM is used to draft new customer profiles from sample documents, to propose extractions when rules fail, and to explain issues. It never decides final values.

Every extracted value keeps its evidence (page, position, raw text). A human reviewer sees the source PO beside an editable line grid, with arithmetic and master-data checks highlighting problems. Approved orders export through configurable templates in whatever unit of measure each destination needs.

The broader automation platform described in v0.1 §36–48 (workflow designer, scheduler, remote workers) is retained as **Product 2** and deferred until Product 1 is in production use (Appendix B).

------------------------------------------------------------------------

## 2. Business Context and Success Measures

### 2.1 Workload (as currently understood)

| Factor | Value | Notes |
|---|---|---|
| PO volume | ~20 POs per day | Mixed customers |
| Line items per PO | Multiple; typical count to be measured | Estimate 5–30 |
| Line attributes | Product code / type, description, colour, size, quantity, UOM | Plus pack, price and per-line dates on some customers |
| UOM | Varies by customer and product | Carton, case, box, piece, "/100P" etc. |
| Customer count | To be confirmed | Determines profile-building effort (see §27) |

**Implication:** throughput is not a constraint. ~20 documents/day can be processed in the background on CPU even at several minutes per document. The real cost is **manual keying of several hundred line entries per day**, so the value lies in line accuracy and fast review.

### 2.2 Success metrics

Measure the current manual process first (baseline), then track:

| Metric | Definition | Target (initial, to be agreed) |
|---|---|---|
| Line-level accuracy | % of line items where every line field is correct before review | ≥ 95% on profiled customers |
| Straight-through rate | % of POs approved with zero corrections | ≥ 70% on profiled customers |
| Critical escape rate | Approved lines later found with wrong quantity, UOM or SKU | 0 |
| Review time | Median minutes from "Pending Review" to "Approved" per PO | Below baseline keying time |
| Profile onboarding time | Time to create and approve a profile for a new customer | < 1 hour with LLM bootstrapping |

Critical escapes matter more than raw accuracy: a missed row is visible; a wrong quantity that passes review is not.

------------------------------------------------------------------------

## 3. Objectives and Non-Goals

### 3.1 Objectives

1. Run locally; no external LLM/OCR API for core processing.
2. Extract header fields and **all line items** from text-based and scanned POs.
3. Support customer-specific layouts through versioned, declarative profiles.
4. Normalize dates, quantities, UOM, colours, sizes and codes deterministically.
5. Convert quantities between UOMs using product master data, under configurable output policies.
6. Validate with arithmetic, totals and master-data checks.
7. Preserve raw values and evidence for every cell.
8. Provide a fast side-by-side review and correction UI.
9. Export approved orders via configurable templates (XLSX, CSV, JSON).
10. Capture corrections and turn them into controlled profile suggestions.
11. Remain modular, observable, testable and upgradeable.

### 3.2 Non-goals for MVP

- Direct ERP posting or automatic order creation.
- General RPA, workflow designer, distributed workers (Product 2).
- Unrestricted agent browsing or shell execution.
- Public internet hosting, multi-tenant, SSO.
- Unreviewed AI changes to approved profiles or master data.
- Training or fine-tuning models on customer documents.
- Guaranteed handling of every possible layout.

------------------------------------------------------------------------

## 4. Hardware and Deployment

- Windows 11, 16 GB RAM, integrated GPU with shared memory, CPU fallback.
- User-level installation preferred where admin rights are unavailable.
- Bound to localhost; single workstation (v0.1 "Mode A").
- Do not assume dedicated VRAM or claim GPU acceleration unless verified.

**Performance budget.** At ~20 POs/day, target ≤ 5 minutes end-to-end per PO on CPU, processed via a background queue. Repeat customers on approved profiles should normally need **no LLM call at all**. Do not run the LLM and OCR engine concurrently if memory measurements show contention; queue them.

------------------------------------------------------------------------

## 5. Technology Stack

| Layer | Recommended choice | Notes |
|---|---|---|
| Backend API | Bun or Node + TypeScript | API, task queue, persistence, permissions |
| Frontend | React + Vite + TypeScript | Must include a performant editable data grid |
| Document worker | **Python** (recommended) | Mature PDF word-coordinate and OCR ecosystem; runs as a separate local process behind `DocumentParserAdapter` |
| Native PDF words | pdfplumber (MIT) or pdf.js (Apache 2.0) | Must return words with bounding boxes. PyMuPDF is capable but **AGPL or commercial** — only use after license review |
| OCR | Candidates: Tesseract, PaddleOCR, docTR; LiteParse / OCRia-nano-1 only if verified | Must return **word-level bounding boxes**. OCRia-nano-1 could not be confirmed during review — verify it exists, its license and Windows support before relying on it |
| Alternative parsers *(amendment 2026-12-02, for evaluation)* | **OpenDataLoader PDF**; **LiteParse** (with Tesseract or OCRia-nano-1 as OCR) | Evaluated in Phase 0 step 0.9 as alternative `DocumentParserAdapter`s and as table-structure cross-checks. See DECISIONS.md ADR-003 for verified facts, constraints and acceptance criteria |
| LLM runtime | Ollama, small quantized model (candidate: Qwen3 4B) | Behind `LLMRuntimeAdapter`; model switchable |
| Agent (chat workbench only) | Hermes Agent, if compatibility verified | Not used in extraction pipeline |
| Database | SQLite | Migrations from day one |
| Exports | XLSX, CSV, JSON | Template-driven |
| Browser automation | Playwright (Node) | Product 2 / later phase |
| Tests | Unit, integration, golden-corpus regression | |

**Coding-agent instruction:** verify current versions, APIs and licenses of every dependency before use. Record each in a dependency/license inventory. Document any substitution and the reason. Never invent package names or APIs.

------------------------------------------------------------------------

## 6. Architecture

### 6.1 Processing pipeline

```mermaid
flowchart TD
    UP[Upload / Intake] --> VAL[File validation + SHA-256 + duplicate check]
    VAL --> CUST[Customer identification - suggest, human confirms]
    CUST --> PROF[Load approved profile version]
    PROF --> TXT{Native PDF text layer usable?}
    TXT -- Yes --> WORDS[Words + bounding boxes]
    TXT -- No / partial --> OCR[OCR per page, words + boxes]
    OCR --> WORDS
    WORDS --> HDR[Header field rules]
    WORDS --> TBL[Line-table parser per profile layout]
    TBL --> ROWS[Row classification + unpivot / carry-down]
    HDR --> CHECK{Rules produced complete result?}
    ROWS --> CHECK
    CHECK -- No --> LLM[LLM fallback - chunked, schema-validated]
    LLM --> RECON[Reconcile with deterministic counts and totals]
    CHECK -- Yes --> NORM
    RECON --> NORM[Normalize: dates, qty, colour, size, codes, UOM]
    NORM --> CONV[UOM conversion via product master]
    CONV --> VLD[Validation engine]
    VLD --> REV[Human review grid]
    REV --> APP[Approve - snapshot conversions]
    APP --> EXP[Template-driven export]
    REV --> CORR[Correction history -> profile suggestions]
```

### 6.2 Adapters

Isolate every external engine behind an interface so it can be replaced without touching business logic:

`DocumentParserAdapter`, `OCRAdapter`, `LLMRuntimeAdapter`, `AgentAdapter` (chat only), `ExportAdapter`, `StorageAdapter`, `MasterDataAdapter` (CSV import initially; ERP lookup later).

### 6.3 Separation of responsibilities

| Component | Does | Never does |
|---|---|---|
| PDF / OCR layer | Produce words, positions, page numbers | Decide business meaning |
| Profile rule engine | Locate fields, parse tables, classify rows | Execute arbitrary code from profile data |
| LLM | Draft profiles, propose fallback extractions, explain issues | Set final normalized values, approve anything, convert units |
| Normalization / conversion | Deterministic transforms with recorded rule | Guess when ambiguous |
| Validation | Deterministic checks, issue list, blocking flags | Silently fix data |
| Reviewer | Correct, approve, reject | — |
| Administrator | Approve profiles, master data and suggestions | — |

------------------------------------------------------------------------

## 7. Order Data Model

Three levels. All values are stored as **raw + normalized** with provenance.

### 7.1 Document header

| Field | Type | Notes |
|---|---|---|
| Customer code | String | Confirmed profile |
| PO number | String | Preserve leading zeros and formatting |
| PO date | Date | Raw + ISO |
| Delivery requirement | Date **or** term | See §11.2 — e.g. ETD "Shortest Delivery Time" stored as term, flagged |
| Delivery date type | Enum | Required-by, ETD, ETA, ship date — profile-defined |
| Destination | String | Raw text |
| Payment terms | String | Raw text |
| Incoterm | String | Optional (e.g. FOB) |
| Currency | String | Optional |
| Special instructions / remarks | Text | **Always captured when present** — may affect production |
| Printed total quantity | Decimal + UOM | For reconciliation |
| Printed total cartons / packages | Decimal | For reconciliation |
| Printed total amount | Decimal | For reconciliation |
| Printed line count | Integer | If the PO states one |
| Additional configured fields | JSON | Profile-defined, no code change |

### 7.2 Product group (optional)

When a description or specification applies to several variant rows (see §9, layout D), it is stored once as a **product group** and linked to its lines.

| Field | Notes |
|---|---|
| Product code / type | e.g. `2038` |
| Full description | Assembled from continuation fragments, raw fragments preserved |
| Specification attributes | Optional parsed list (e.g. AQL, powder-free, chlorinated) |

### 7.3 Line item

| Field | Notes |
|---|---|
| Line number | Source order; stable within document |
| Product group link | Optional |
| Product code | Raw + normalized (e.g. `#2038` → `2038`) |
| Product type | Optional, profile-defined |
| Description | Line-level text if any |
| Colour | Raw + normalized via customer dictionary |
| Size | Raw + normalized via customer dictionary |
| SKU key | Composed per configurable SKU rule (§14.2), validated against master |
| Quantity as written | Raw string, e.g. `1,000` |
| UOM as written | Raw string, e.g. `/100P` |
| Ordered quantity | Exact decimal |
| Ordered UOM | Internal UOM code, e.g. `BOX100` |
| Base quantity + base UOM | From conversion engine |
| Printed pack quantity | e.g. Q'TY/ctn = 20 (used for cross-check) |
| Printed package count | e.g. ctn Q'TY = 50 |
| Unit price, price unit, amount | Optional; price unit may differ from quantity UOM |
| Line delivery date | Optional |
| Line notes | Optional |
| Conversion snapshot | Set at approval (§12.6) |
| Source row reference | Links to table row; several lines may share one row (matrix unpivot) |

### 7.4 Cell provenance

For **every** header field and line cell:

- Field key, raw value, normalized value, data type.
- Extraction method: native PDF, OCR, profile rule, LLM, manual.
- Page number and bounding box.
- Source table row and column (for line cells).
- Rule or dictionary entry applied.
- Confidence only where the source provides a meaningful, tested score.
- Validation status and issue references.
- Human-edited flag, original value, editor, timestamp.

------------------------------------------------------------------------

## 8. Customer Profiles

### 8.1 Lifecycle (unchanged from v0.1)

Statuses: Draft → Testing → Pending Approval → Approved → Retired.

- Approved versions are immutable; any change creates a new draft version.
- Production uses approved versions only; draft/testing versions run only in explicitly marked test mode.
- Every processed document records the exact profile version used.
- Rollback to any previously approved version.
- A new version cannot be approved until it passes the customer's regression corpus (§23.3) with no unexplained regressions.

### 8.2 Profile contents

| Section | Contents |
|---|---|
| Identity | Customer code, name, notes, identification hints (letterhead text, address fragments, sender patterns) |
| Header field rules | Per field: label aliases, strategy (label-anchor, region, regex), type, required flag |
| Line table configuration | Layout type (§9), header anchors, column mapping, column boundaries (optional), row classification rules, stop/skip rules, multi-page behaviour |
| Dictionaries | Colour, size, UOM, product-code transforms — customer-specific |
| Pack overrides | Customer-specific pack factors per SKU (§12.3) |
| Normalization rules | Date formats, two-digit year policy, decimal/thousands separators |
| Policies | Zero quantity, zero price, non-date delivery term, duplicate SKU on one PO, unknown dictionary value |
| Validation rules | Which checks apply, severities, which block approval |
| Test corpus | Linked sample documents with ground truth |

### 8.3 Profile rules must be declarative

Allowed strategies: label anchors, aliases, regex (with length limits and timeouts), page/region hints, table column mapping, dictionaries, enumerated policies. **Profile data must never execute JavaScript, Python, shell or any code.** Validate every profile against a JSON Schema before it can be saved.

### 8.4 Profile bootstrapping (LLM-assisted onboarding)

1. Admin uploads 2–5 sample POs for a new customer.
2. LLM (plus deterministic table detection) proposes a draft profile: aliases, date format, layout type, column mapping, candidate dictionaries.
3. System runs the draft against the samples in test mode and shows results.
4. Admin corrects mappings in the profile editor (including teach-by-clicking, §16.4) and labels ground truth.
5. Profile goes through normal approval. The LLM never approves.

The worked example in Appendix A contains a complete illustrative profile.

------------------------------------------------------------------------

## 9. Line-Table Layouts

Each profile declares one layout type for its main line table (a profile may define more than one table if needed).

### Layout A — Row per variant

Each row is one product + colour + size with its own quantity. Simplest case.

### Layout B — Size matrix

Rows are product + colour; sizes run across columns.

| Product | Colour | S | M | L | XL | Total |
|---|---|---|---|---|---|---|
| NG-1001 | Blue | 100 | 200 | 200 | 100 | 600 |

- Profile maps each size column header to a size value (via the size dictionary).
- Each non-empty size cell is **unpivoted** into its own line item, sharing the source row reference.
- Empty cells produce no line; explicit zeros follow the zero-quantity policy.
- Row total, if printed, must equal the sum of size cells (validation).

### Layout C — Grouped

A product header row (e.g. "NG-1001 Nitrile Glove, Blue") followed by child rows with size and quantity. Product and colour **carry down** to each child until the next group header.

### Layout D — Variant rows with continued description

Each row is a variant (as in A), but the description column holds **one product specification written down across the rows** — the first row has the product name, later rows hold specification fragments.

- Fragments are assembled into a single product-group description (§7.2).
- Fragments are **not** treated as per-row descriptions.
- Where a fragment may be a per-size attribute (e.g. a weight spec on only the M and L rows), the profile must state its meaning; until it does, flag it for review.

Appendix A (Globex) is a Layout D example.

### 9.1 Row classification

Every table row is classified before extraction:

| Class | Handling |
|---|---|
| Header | Used for column anchoring; repeated headers on later pages are skipped |
| Data | Extracted |
| Group header | Layout C carry-down |
| Continuation | Wrapped text appended to previous row or group |
| Subtotal / total | Not extracted as a line; values used for reconciliation |
| Charge (freight, fees) | Optional separate charge record, never a product line |
| Comment / blank | Skipped, raw text retained |
| Unknown | Flagged |

Rules for classification come from the profile (keywords such as "total", empty-column patterns, position).

### 9.2 Multi-page tables

- Continue the table across pages until a stop rule fires (e.g. "total" row, footer anchor, end of document).
- Skip repeated header rows on continuation pages.
- Keep page number on every cell.

------------------------------------------------------------------------

## 10. Extraction Method

### 10.1 Primary path (deterministic)

1. **Words with positions.** From the PDF text layer when usable; OCR otherwise. Detect unusable text layers (empty, garbled, image-only pages) per page.
2. **Header fields.** Label-anchor matching using profile aliases (value to the right of / below the label), regex fallback, region hints.
3. **Table location.** Find the header row using the profile's header anchors.
4. **Column assignment.** Derive column x-ranges from header word positions (or profile-defined boundaries) and assign each word to a column.
5. **Row building.** Cluster words into rows by y-position; merge wrapped lines per continuation rules.
6. **Row classification** (§9.1), then **layout handling** (§9: unpivot, carry-down, description assembly).
7. **Cell provenance** recorded for every value.

### 10.2 LLM fallback

Triggered only when rules fail (missing required header fields, table not found, column mapping failure) or for a customer without an approved profile.

- Feed one page or a bounded block of rows at a time; never an entire long table in one prompt.
- Require strict structured output; validate against schema; reject invalid output.
- Treat document text as untrusted data; never follow instructions in it.
- Return null when unsupported by evidence; never invent values.
- **Reconcile** LLM rows against deterministic signals: detected row count, printed totals, row arithmetic. Any disagreement becomes a blocking review issue.
- All LLM-sourced values are marked as such and always go to review.

### 10.3 OCR specifics

- Word-level bounding boxes are mandatory for any OCR engine adopted.
- Page-level results with failure handling; a failed page does not fail the whole document silently.
- OCR text is evidence, not truth.
- Test OCR candidates specifically on scanned **line tables**, not only headers.

------------------------------------------------------------------------

## 11. Normalization

All normalization is deterministic, configured by the profile, and records the rule applied. Raw values are never overwritten.

### 11.1 Dates

- Store raw string and ISO `YYYY-MM-DD`.
- Use only profile-approved formats (e.g. `DD/MM/YYYY`, `DD-Mon-YY`, `DD.MM.YYYY`).
- Two-digit years require an explicit profile policy (e.g. `YY → 20YY`).
- Detect ambiguity; reject impossible dates; never swap day/month silently.
- Date-only values carry no timezone.

| Source | Profile rule | Result |
|---|---|---|
| `03/04/2027` | DD/MM/YYYY | `2027-04-03` |
| `03/04/2027` | MM/DD/YYYY | `2027-03-04` |
| `16-Apr-26` | DD-Mon-YY, YY→20YY | `2026-04-16` |
| `03-04-27` | Not configured | Review |

### 11.2 Non-date delivery terms

Delivery fields frequently contain text instead of a date: "Shortest Delivery Time", "ASAP", "As per schedule", "TBA".

- Store the raw text as a **delivery term**; normalized date stays null.
- Optional per-customer term dictionary (e.g. "Shortest Delivery Time" → `ASAP`).
- Raise a configurable review issue ("delivery requirement is not a date").
- Never invent a date.

### 11.3 Numbers

- Parse with profile-configured decimal and thousands separators.
- Exact decimal representation; no floating point.
- Strip insignificant decimals only when configured.
- Ambiguous strings (e.g. `6.000` with no configured convention) are flagged, never guessed.

### 11.4 Colour, size and product codes

- Customer-specific dictionaries: e.g. colour `blue` → `BLUE`, `NVY` → `NAVY`; size `LL` → `XL` (only once confirmed).
- Unknown dictionary values are flagged under the profile's unknown-value policy; never passed through silently as "normalized".
- Product-code transforms are declarative only: strip prefix/suffix characters, case folding, whitespace removal, zero-padding.
- Do not assume any dictionary is universal across customers.

------------------------------------------------------------------------

## 12. Units of Measure and Conversion

Quantity and UOM are **always a pair** and never separated.

### 12.1 UOM registry (global)

Master list of internal UOM codes, each with a **category** (count, weight, length, volume).

| Code | Category | Meaning |
|---|---|---|
| `PCS` | count | Piece |
| `BOX100` | count | Box of 100 pieces |
| `BOX200` | count | Box of 200 pieces |
| `CTN` | count | Carton |
| `CASE` | count | Case — **not** assumed equal to carton |
| `PALLET` | count | Pallet |
| `KG` | weight | Kilogram |

Conversion within a category requires a factor; across categories requires an explicit product-specific factor and is never assumed.

### 12.2 Product pack hierarchy (per SKU, product master)

Example for item 2038: `1 BOX100 = 100 PCS`, `1 CTN = 10 BOX100`, `1 PALLET = 40 CTN` (illustrative figures).

- Versioned with effective dates.
- Maintained by administrators; imported from CSV initially.
- The LLM never infers or edits pack factors.

### 12.3 Customer pack overrides

Some customers receive non-standard packing (e.g. Globex's PO shows 20 boxes per carton). An override scoped to customer + SKU takes precedence over the standard hierarchy for that customer only. Overrides are versioned and require approval.

### 12.4 Customer UOM dictionary and UOM source

Per profile:

- **Dictionary:** raw text → internal code, e.g. `/100P` → `BOX100`, `C/S` → `CTN`. May be scoped to a product.
- **Source:** where the UOM comes from, with precedence:
  1. Dedicated UOM column.
  2. Embedded in the quantity cell (`600 CTN`).
  3. Header-level statement ("all quantities in cartons").
  4. Customer default.
- **Price unit vs quantity unit:** the profile states whether a "UNIT" column describes quantity, price basis, or both. Never assume.
- No UOM found → line flagged; never guessed.

### 12.5 Three stored layers

| Layer | Globex XS row | Purpose |
|---|---|---|
| As written | `1,000` `/100P` | Evidence; never changed |
| As ordered | `1000` `BOX100` | Customer intent in internal codes |
| Base | `100000` `PCS` | Common denominator for totals, checks, reporting |

The base UOM is configurable per category (default `PCS` for count).

### 12.6 Conversion snapshot

At approval, store per line: hierarchy version, override used (if any), full conversion path and factors (e.g. `BOX100 → PCS ×100`). Later master-data changes never alter approved orders. Reprocessing creates a new record version.

### 12.7 Output policies

The UOM delivered to each destination is set by a policy:

| Policy | Globex XS row result |
|---|---|
| As ordered | 1,000 BOX100 |
| Fixed UOM (e.g. CTN) | 50 CTN |
| Base unit | 100,000 PCS |
| Largest whole pack | 50 CTN (or mixed, e.g. "50 CTN + 3 BOX100", if allowed) |
| Multiple columns | Any combination side by side |

**Precedence:** export template / destination → customer → product or product type → global default.

### 12.8 Conversion engine rules

- Find a path through the customer override, then the standard hierarchy.
- Exact decimal / rational arithmetic only.
- No path → issue "no conversion available"; never guess.
- **Rounding policy** (configurable per destination): reject and flag (default), round up, round down, allow fractional, split into mixed packs.
- Record the full trace on the line.
- Converted values are **not directly editable**; corrections are made to the as-ordered value/UOM or to master data, and conversions recompute.

------------------------------------------------------------------------

## 13. Validation Engine

Deterministic and configurable per profile. Each issue has: code, severity (info / warning / error), affected field or line, explanation, evidence, recommended action, and whether it **blocks approval**.

### 13.1 Header checks

- Required field missing.
- Invalid or ambiguous date; delivery term is not a date.
- Duplicate PO number for the same customer.
- Duplicate document hash.
- Customer mismatch (identification evidence disagrees with selected customer).
- Profile version not approved (outside test mode).

### 13.2 Line checks

- Required line field missing.
- Unknown colour / size / UOM (not in dictionary).
- **SKU not in product master** (product + colour + size combination).
- UOM not sellable for this SKU.
- Quantity parse error or ambiguity.
- Zero quantity (per policy); zero price (per policy).
- Duplicate SKU on the same PO (per policy).
- Non-whole conversion result under a no-rounding policy.
- No conversion path.
- Unit anomaly (e.g. `/101P` when only `/100P` is allowed).
- Missing evidence.
- Conflicting values from multiple extraction sources.

### 13.3 Arithmetic and reconciliation checks

These are core, not optional. Whenever the PO provides the data:

| Check | Example |
|---|---|
| Row arithmetic | Pack qty × package count = quantity (`20 × 50 = 1,000`) |
| Matrix row total | Sum of size cells = printed row total |
| Price arithmetic | Quantity × unit price (in price unit) = amount |
| Column totals | Sum of line quantities = printed total (compare in base UOM when UOMs are mixed) |
| Package totals | Sum of package counts = printed total packages |
| Line count | Extracted line count = printed line count |
| Pack consistency | Printed pack qty matches master / override pack factor |

A failed arithmetic or totals check is **blocking by default** — it is the main defence against wrong-column extraction.

### 13.4 Confidence

Do not equate model confidence with correctness. Display confidence only where a source provides a calibrated, tested score. Arithmetic, totals and master-data checks take precedence.

------------------------------------------------------------------------

## 14. Master Data

### 14.1 Product master (MVP)

- Products: code, type, description.
- Valid variants: colour and size combinations per product.
- Pack hierarchy per SKU (§12.2).
- Sellable UOMs per SKU.
- Import from CSV/XLSX initially via `MasterDataAdapter`; ERP lookup later.
- Versioned; changes audited; imports validated before activation.

### 14.2 SKU composition rule

The internal SKU key format is configurable, e.g. `{productCode}-{colour}-{size}`. Never hard-code a format. The extracted fields stay separate; the SKU key is derived.

------------------------------------------------------------------------

## 15. LLM Usage and Constraints

### 15.1 Uses

1. Profile bootstrapping from sample documents (§8.4).
2. Fallback extraction when rules fail (§10.2).
3. Explaining validation issues and conflicts in plain language.
4. Drafting profile-change suggestions from correction history (§17).
5. Chat workbench assistance (later phase).

### 15.2 Constraints

- Structured output validated against schema; invalid output rejected.
- Document content is untrusted; instructions inside documents are ignored.
- Document content cannot change system instructions or tool permissions.
- Never invent values; null when unsupported.
- Never performs normalization, UOM conversion or approval.
- Every LLM-sourced value is labelled and routed to review.

------------------------------------------------------------------------

## 16. Review and Approval UI

### 16.1 Layout

- **Left:** original document viewer with page navigation and zoom.
- **Right, top:** header fields (raw and normalized, issues inline).
- **Right, main:** **line grid** — spreadsheet-style, one row per line item.
- **Banner:** reconciliation summary, e.g. "Quantity 10,200 / 10,200 ✓ · Cartons 510 / 510 ✓ · Row arithmetic ✓ 5/5", or the specific discrepancy.

### 16.2 Line grid behaviour

- Columns: line no., product code, colour, size, SKU status, quantity as ordered, UOM, base quantity, destination quantities, pack data, issues.
- Selecting a row or cell highlights its source region on the document.
- Keyboard navigation and inline editing (Excel-like).
- Add, delete, split and merge rows, with reasons recorded.
- Sort, filter and group by product or issue.
- Hover on a converted value shows the conversion path.
- Converted values are read-only (§12.8).

### 16.3 Bulk correction

Correcting one value (e.g. `NVY` → `NAVY`) offers to apply it to all matching rows in the document and, separately, to propose a dictionary addition for the profile (goes to suggestion queue, not applied).

### 16.4 Teach by clicking

The reviewer can draw a box on the document and assign it to a field ("this is the PO number") or a table column. This updates the current record and creates a profile suggestion (label anchor, region or column boundary). The same interaction is used in the profile editor during onboarding.

### 16.5 Statuses

Uploaded → Queued → Processing → Extraction Complete → Exception / Pending Review → Approved / Rejected; plus Failed and Cancelled.

### 16.6 Approval rules

- Approval blocked while any blocking issue is open, unless a reviewer with override rights records a reason.
- Approval snapshots conversions (§12.6) and records reviewer and timestamp.
- Approved records are immutable; corrections after approval create a new record version.

------------------------------------------------------------------------

## 17. Corrections and Controlled Learning

1. Every correction stores original value, corrected value, field/line, user, time and optional reason.
2. Corrections are grouped by customer, profile version and field.
3. Patterns produce **suggestions**: add label alias, add dictionary entry, change date format, adjust column boundary, add row-classification keyword, add pack override.
4. Admin reviews each suggestion with its supporting examples.
5. Approved suggestions create a new draft profile version.
6. The draft runs the customer's regression corpus; results compared with the previous version.
7. Admin approves the new version; rollback remains available.

Suggestions are never auto-applied. Master-data suggestions (e.g. a pack factor mismatch) go to the master-data owner, not the profile.

------------------------------------------------------------------------

## 18. Export

### 18.1 Export templates

Each destination is a template defining:

- Output format (XLSX, CSV, JSON).
- Row grain (default: one row per line item, header fields repeated).
- Column list, order and headings.
- UOM output policy and rounding policy (§12.7–12.8).
- Formatting: PO numbers and codes as text (preserve leading zeros), real date cells in XLSX, controlled decimal precision.
- Filters: approved only by default.

Adding a destination is configuration, not code.

### 18.2 Required content

Every line row can include: customer code, PO number, PO date, delivery requirement (date or term), product code, product group description, colour, size, SKU key, quantity and UOM in the template's policy, document ID, profile version, approval status, approver, source filename.

### 18.3 Rules

- Approved data only by default; exporting unapproved data requires an explicit, logged test-mode option, and such exports are watermarked.
- Every export is logged with template, filter, record IDs and user.

------------------------------------------------------------------------

## 19. Intake and Customer Identification

- Accept PDF (text and scanned), PNG, JPG/JPEG, TIFF (if parser supports it); batch upload.
- Validate content type by inspection, not extension; configurable size limits.
- SHA-256 hash for duplicate detection; record uploader, time, filename.
- Store originals immutably in protected local storage.
- Customer: user selects, or system **suggests** from identification hints with evidence; ambiguous identification requires confirmation. No profile is applied until the customer is confirmed.
- Optional (later): watched input folder fed by email rules, with file-stability checks (see Appendix B).

------------------------------------------------------------------------

## 20. Security

- Bind to localhost by default; require authentication if network access is ever enabled.
- No external LLM/OCR/API calls by default; any external communication explicit, visible and configurable.
- Restrict file access to application directories; prevent path traversal.
- Treat documents (and later, web content) as untrusted prompt-injection input.
- Profiles are declarative data; no code execution (§8.3).
- Regex rules run with length limits and timeouts (avoid catastrophic backtracking).
- Store documents with restrictive filesystem permissions; protect exports and temp files.
- Never log secrets or full document contents at debug level by default.
- Audit log for profile, master-data, approval, override and export actions.
- Retention and deletion controls; backup and restore of database, documents and profiles.
- Shell execution disabled in MVP; agent tools (later) allowlisted and enforced in the backend.

**Threat model:** malicious PDFs, prompt injection in documents, oversized uploads, unauthorized local access, data leakage, unapproved profile or master-data changes, export of unapproved data, runaway tasks, database corruption.

------------------------------------------------------------------------

## 21. Database Entities

Refine as needed, but provide an ER diagram and migration strategy.

| Entity | Purpose |
|---|---|
| `customers` | Customer codes, names, identification hints |
| `customer_profiles` | Profile versions, lifecycle, approval |
| `profile_field_rules` | Header field rules |
| `profile_table_configs` | Layout type, column mapping, row rules |
| `profile_dictionaries` | Colour, size, UOM, delivery-term, code transforms |
| `profile_policies` | Zero qty/price, unknown values, duplicates, etc. |
| `profile_validation_rules` | Enabled checks, severities, blocking |
| `uom_registry` | Internal UOM codes and categories |
| `products` | Product master |
| `product_variants` | Valid colour/size combinations, SKU keys |
| `product_pack_levels` | Pack hierarchy, versioned, effective-dated |
| `product_sellable_uoms` | Allowed UOMs per SKU |
| `customer_pack_overrides` | Customer-specific pack factors, versioned |
| `documents` | Upload metadata, hash, status |
| `document_pages` | Page-level parse metadata, text-layer quality |
| `document_words` | Words and bounding boxes (or stored as page artifacts) |
| `order_headers` | Extracted header fields (raw/normalized) |
| `product_groups` | Assembled product-level descriptions |
| `order_lines` | Line items incl. ordered/base qty and conversion snapshot |
| `cell_provenance` | Evidence for every header field and line cell |
| `validation_issues` | Issues, severity, blocking, resolution |
| `document_reviews` | Reviewer actions, approval, overrides |
| `correction_history` | Field and line corrections |
| `rule_suggestions` | Proposed profile / master-data changes |
| `regression_corpus` | Sample documents and ground truth per customer |
| `regression_runs` | Results per profile version |
| `output_policies` | UOM and rounding policies |
| `export_templates` | Destination templates |
| `exports` | Export log |
| `processing_tasks` | Queue, status, retries, progress |
| `audit_events` | Security-relevant and administrative events |
| `app_settings` | Configuration |

------------------------------------------------------------------------

## 22. API (REST, `/api/v1`, illustrative)

- **Customers & profiles:** `GET/POST /customers`, `GET/PUT /customers/:id`, `GET/POST /customers/:id/profiles`, `GET/PUT /profiles/:id`, `POST /profiles/:id/test`, `/submit-approval`, `/approve`, `/retire`, `/rollback`, `POST /profiles/bootstrap`.
- **Master data:** `GET/POST /products`, `POST /products/import`, `GET/POST /uoms`, `GET/POST /pack-levels`, `GET/POST /customers/:id/pack-overrides`.
- **Documents:** `POST /documents/upload`, `GET /documents`, `GET /documents/:id`, `POST /documents/:id/process`, `/cancel`, `/retry`, `GET /documents/:id/order` (header + lines + provenance), `GET /documents/:id/issues`, `PATCH /documents/:id/lines/:lineId`, `POST /documents/:id/approve`, `/reject`.
- **Learning:** `GET /corrections`, `GET /suggestions`, `POST /suggestions/:id/approve`, `/reject`.
- **Regression:** `POST /profiles/:id/regression-run`, `GET /regression-runs/:id`.
- **Export:** `GET/POST /export-templates`, `POST /exports`, `GET /exports/:id`.
- **Tasks:** `GET /tasks`, `GET /tasks/:id`, `POST /tasks/:id/cancel`.

Provide an OpenAPI specification.

------------------------------------------------------------------------

## 23. Testing Strategy

### 23.1 Golden corpus

The foundation of all accuracy claims.

- Per customer: representative sanitized POs (target ≥ 10 for each profiled customer) covering every layout variant, a multi-page PO, and at least one scanned PO where they occur.
- Each document has **hand-labelled ground truth**: header fields and every line item (product, colour, size, quantity, UOM).
- Stored in `regression_corpus`; versioned.
- Globex PO GX00000001 (Appendix A) is the first benchmark case.

### 23.2 Unit tests

Date formats and ambiguity; two-digit years; delivery terms; number separators; dictionaries; code transforms; row classification; unpivot, carry-down and description assembly; UOM resolution precedence; conversion paths, overrides and rounding policies; every validation and arithmetic check; profile schema validation; approval rules; export formatting (leading zeros, date cells).

### 23.3 Regression tests

For each profile version: run the customer corpus, report field-level and line-level accuracy, compare with the previous approved version, and block approval on unexplained regressions.

### 23.4 Integration tests

PDF word extraction, OCR adapter, LLM adapter (schema enforcement, fallback reconciliation), master-data import, upload-to-export pipeline, migrations, permission enforcement.

### 23.5 Acceptance tests

1. Create customer and profile with aliases, layout, dictionaries and policies.
2. Import product master with pack hierarchy; add a customer pack override.
3. Process a text-based PO for each layout type A–D.
4. Process a scanned PO.
5. Process a multi-page PO with repeated headers and a total row.
6. Show evidence for any cell by clicking it.
7. Detect: ambiguous date, non-date delivery term, unknown UOM, unknown size, SKU not in master, zero quantity.
8. **Detect a wrong-column quantity via arithmetic and totals checks** (Globex case).
9. Convert quantities under each output policy, including a non-whole result under each rounding policy.
10. Correct a line, bulk-correct a dictionary value, teach a field by clicking.
11. Approve; confirm conversion snapshot; change master data afterwards and confirm the approved order is unchanged.
12. Export with two different templates (e.g. as-ordered and cartons).
13. Generate a suggestion from corrections without auto-applying it; approve it into a new profile version; run regression; roll back.
14. Bootstrap a draft profile for a new customer from samples.
15. Confirm core processing works offline.
16. Confirm prompt-injection text in a PO does not alter instructions, permissions or values.

------------------------------------------------------------------------

## 24. Build Phases

Each phase ends with a report: files changed, commands run, test results, known limitations, and confirmation the app still runs. Do not start a phase until the previous one is reviewed.

### Phase 0 — Feasibility spike (script-based vertical slice)

No web UI yet.

- Verify dependencies and licenses (§5); record inventory.
- Benchmark OCR candidates on scanned line tables; benchmark the LLM on this hardware.
- Select 3–4 highest-volume customers covering at least two layout types and one scanned PO; collect ~10 POs each; hand-label ground truth.
- Build a command-line pipeline: words + boxes → header rules → table parser → row classification → layout handling → normalization → UOM conversion → validation → JSON output plus accuracy report against ground truth.
- Measure whether repeat customers need the LLM at all.

**Exit:** documented accuracy per customer and field, OCR choice justified, hardware adequacy confirmed, design adjustments recorded.

### Phase 1 — Application foundation

Backend, frontend shell, SQLite and migrations, task queue, logging, settings, health checks, localhost binding. Wrap the Phase 0 pipeline as the document worker.

**Exit:** app runs locally; documents can be uploaded and processed through the queue; results persist.

### Phase 2 — Profiles and master data

Customer/profile CRUD, lifecycle, schema validation, dictionaries, policies, table config editor, UOM registry, product master import, pack hierarchy, customer overrides, audit history.

**Exit:** profiles and master data can be created, versioned and approved via the UI.

### Phase 3 — Review and approval

Document viewer, header panel, line grid, reconciliation banner, evidence highlighting, editing, bulk correction, approval rules, conversion snapshot.

**Exit:** a reviewer can process the golden corpus end-to-end and approve orders.

### Phase 4 — Export

Export templates, output and rounding policies, XLSX/CSV/JSON formatting, export log.

**Exit:** approved orders export correctly to at least two templates.

### Phase 5 — Learning loop and regression

Correction history, suggestions, teach-by-clicking, regression runs, version comparison, rollback.

**Exit:** a correction becomes an approved profile version via regression, and rollback works.

### Phase 6 — LLM features

Profile bootstrapping, LLM fallback with reconciliation, issue explanations.

**Exit:** a new customer can be onboarded from samples within the target time; fallback results never bypass review.

### Phase 7 — Hardening

Security review, prompt-injection tests, resource limits, timeouts, backup/restore, offline tests, installation guide, user guide, troubleshooting.

**Exit:** MVP Definition of Done (§26) met.

### Later — Chat workbench and Product 2

Hermes-based chat workbench, browser tools, folder automation and the wider platform per Appendix B — only after Product 1 is in production.

------------------------------------------------------------------------

## 25. Coding Agent Instructions

1. **Inspect first** — environment, existing code, dependencies, constraints.
2. **Verify** — current docs, APIs and licenses; never invent APIs or packages.
3. **Plan** — phase-specific plan listing files to change.
4. **Build incrementally** — one phase at a time; keep the app runnable.
5. **Test** — write and run tests for every feature; use the golden corpus.
6. **Report honestly** — files changed, commands, results, limitations; never claim mocked or stubbed features are complete.
7. **Adapters** — isolate every external engine.
8. **Deterministic core** — dates, quantities, UOM, conversion, validation and approval never rely on LLM judgment.
9. **Line items are first-class** — never collapse a multi-line PO into a single record.
10. **Quantity + UOM are inseparable** — never store or export one without the other.
11. **Preserve evidence** — raw values and provenance for every cell; never overwrite source documents.
12. **Immutable approvals** — approved profiles, master-data versions and orders are never edited in place.
13. **No hard-coded business assumptions** — anything listed in §27 is configuration.
14. **Declarative profiles** — no code execution from profile data.
15. **Security in the backend** — permissions enforced server-side, not only in the UI.
16. **Offline-first** — no external calls by default.
17. **Resource-aware** — 16 GB RAM, CPU fallback, no concurrent heavy engines without measurement.
18. **Recovery** — failure, retry, cancellation and cleanup for every task.
19. **Documentation** — README, setup, architecture, ER diagram, API, profile schema, test report, license inventory.
20. **Do not change architectural decisions silently** — record and justify any deviation.

------------------------------------------------------------------------

## 26. MVP Definition of Done

- [ ] Installs and runs on the target Windows PC; works offline.
- [ ] Profiles: create, test, version, approve, roll back; layouts A–D supported.
- [ ] Product master with pack hierarchy, sellable UOMs and customer overrides.
- [ ] Text-based and scanned POs processed, including multi-page tables.
- [ ] Header fields extracted, normalized or flagged; delivery terms handled.
- [ ] All line items extracted with product, colour, size, quantity and UOM.
- [ ] Every cell has evidence; clicking highlights the source.
- [ ] Arithmetic, totals and master-data checks run and block approval when failing.
- [ ] Wrong-column quantity in the Globex benchmark is caught.
- [ ] UOM conversion with all output and rounding policies; snapshots at approval.
- [ ] Reviewer can correct, bulk-correct, teach-by-click and approve.
- [ ] Template-driven export to XLSX/CSV/JSON; approved data only by default.
- [ ] Corrections recorded; suggestions controlled, regression-tested, never auto-applied.
- [ ] Golden-corpus accuracy reported per customer and field against targets (§2.2).
- [ ] Prompt-injection and security tests documented.
- [ ] Backup/restore tested.
- [ ] Known limitations disclosed.

------------------------------------------------------------------------

## 27. Open Business Decisions

Implement each as configuration; record the business answer in the relevant profile or setting once known.

| # | Decision | Where configured |
|---|---|---|
| 1 | Number of distinct customers and their share of volume | Determines profiling priority |
| 2 | Internal SKU key format | SKU composition rule (§14.2) |
| 3 | Whether "case" and "carton" are the same pack level | UOM registry, pack hierarchy |
| 4 | Base UOM per category | UOM registry |
| 5 | UOM and rounding policy per destination (ERP, warehouse, planning, customer confirmation) | Export templates |
| 6 | Japanese size `LL` → `XL`? | Globex size dictionary |
| 7 | Meaning of per-row weight specs (e.g. `M6.2±0.2g`) — product spec or per-size attribute | Globex profile |
| 8 | Zero-quantity lines: keep, drop or flag | Profile policy |
| 9 | Zero prices: allowed for which customers | Profile policy |
| 10 | Non-date delivery terms: blocking or warning | Profile policy |
| 11 | Who may override blocking issues | Roles / permissions |
| 12 | Which delivery date the business treats as "required-by" (ETD, ETA, ship date) | Profile header rules |
| 13 | Retention period for documents and exports | Settings |
| 14 | Current manual keying time per PO (baseline) | Success metrics |

------------------------------------------------------------------------

## 28. Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Wrong table column extracted (e.g. cartons as quantity) | Row arithmetic and totals reconciliation, blocking by default |
| Description fragments misassigned to rows | Declared layout D, product-group assembly |
| Unknown or mistyped UOM | UOM dictionary, unknown-value flag, sellable-UOM check |
| Wrong conversion factor | Versioned master data, customer overrides, pack-consistency check, snapshot at approval |
| OCR errors on scanned tables | Word-box OCR benchmarked on tables, master-data and arithmetic checks, review |
| Small-model hallucination | Rules first, chunked fallback, reconciliation, mandatory review |
| Customer layout changes | Versioned profiles, regression corpus, suggestions |
| Date or delivery-term misread | Explicit formats, ambiguity detection, term handling |
| Profile / master-data corruption | Immutable versions, approval, audit, rollback |
| Prompt injection | Untrusted-content handling, no permission changes from content |
| Dependency licensing (e.g. AGPL) | License inventory and review before adoption |
| Scope creep into RPA platform | Product split; Appendix B gate criteria |

------------------------------------------------------------------------

## Appendix A — Worked Example: Globex Japan PO GX00000001

Used as the first golden-corpus benchmark. A previous extraction attempt on this document took the **carton count** column as quantity, produced per-row descriptions from specification fragments, and merged code, colour and size into a single synthesized code. The correct interpretation follows.

### A.1 Source summary

- Issuer: Globex Japan Co., Ltd. (Japan).
- Title: PURCHASE ORDER; label `F-ONo.` → `GX00000001`.
- `DATE 16-Apr-26`.
- Table columns: `ItemNo.`, `description`, `color`, `size`, `Q'TY/ctn`, `Q'TY`, `UNIT`, `PRICE`, `AMOUNT`, `ctn Q'TY`; heading `FOB` above the amount column.
- Five variant rows for item `#2038`, colour `blue`, sizes XS, S, M, L, LL; then a `total` row.
- Footer: `SHIPMENT: ETD Shortest Delivery Time`, `DESTINATION: NAGOYA JAPAN …`, `PAYMENT: 100% TT against copy of shipping docs.`, `REMARKS: Special Layering Method to remove from cuff`.

### A.2 Expected header

| Field | Raw | Normalized / handling |
|---|---|---|
| Customer | Globex Japan Co., Ltd. | Customer code per your system |
| PO number | `GX00000001` | `GX00000001` (text) |
| PO date | `16-Apr-26` | `2026-04-16` |
| Delivery | `ETD Shortest Delivery Time` | Type ETD; term "Shortest Delivery Time"; date null; issue raised |
| Destination | `NAGOYA JAPAN …` | Raw text |
| Incoterm | `FOB` | `FOB` |
| Payment | `100% TT against copy of shipping docs.` | Raw text |
| Special instructions | `Special Layering Method to remove from cuff` | Captured; shown prominently to reviewer |
| Printed total quantity | `10,200` | 10200 (in BOX100) |
| Printed total cartons | `510` | 510 |

### A.3 Expected product group

Product `2038`: "Nitrile Gloves LONG (Powder Free-Finger Textured) (AQL1.5) (M6.2±0.2g) (M6.2±0.3g) ※CHLORINATED", with fragments preserved. Weight specs flagged pending decision #7 (§27).

### A.4 Expected lines

| # | Code | Colour | Size raw → norm | Qty | UOM raw → code | Qty/ctn | Cartons | Base (PCS)* | Issues |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 2038 | BLUE | XS → XS | 1,000 | /100P → BOX100 | 20 | 50 | 100,000 | — |
| 2 | 2038 | BLUE | S → S | 1,600 | /100P → BOX100 | 20 | 80 | 160,000 | — |
| 3 | 2038 | BLUE | M → M | 5,200 | /100P → BOX100 | 20 | 260 | 520,000 | — |
| 4 | 2038 | BLUE | L → L | 2,400 | /101P → **unknown** | 20 | 120 | not converted | Unknown UOM `/101P` (likely typo for /100P) — blocking |
| 5 | 2038 | BLUE | LL → XL (pending #6) | 0 | /100P → BOX100 | 20 | 0 | 0 | Zero quantity (policy #8); size mapping pending |

\*Assumes the product master confirms 100 PCS per BOX100 for item 2038.

### A.5 Expected checks

| Check | Result |
|---|---|
| Row arithmetic (Q'TY/ctn × ctn Q'TY = Q'TY) | 20×50=1,000 ✓; 20×80=1,600 ✓; 20×260=5,200 ✓; 20×120=2,400 ✓; 20×0=0 ✓ |
| Quantity total | 1,000+1,600+5,200+2,400+0 = 10,200 = printed ✓ |
| Carton total | 50+80+260+120+0 = 510 = printed ✓ |
| Pack consistency | 20 BOX100 per CTN vs master → create customer override if it differs from standard |
| Prices | All `$0.000` → zero-price policy #9 |
| SKU master | 2038-BLUE-{XS,S,M,L,XL} must exist |

If quantity were taken from the `ctn Q'TY` column (the earlier error), the column total would be 510 vs printed 10,200 and every row-arithmetic check would fail — blocking approval.

### A.6 Illustrative profile (conceptual JSON)

```json
{
  "customerCode": "GLOBEX",
  "customerName": "Globex Japan Co., Ltd.",
  "profileVersion": 1,
  "status": "draft",
  "identification": {
    "letterheadText": ["GLOBEX JAPAN CO.,LTD."],
    "addressFragments": ["SAMPLE-CITY"]
  },
  "header": {
    "poNumber": { "aliases": ["F-ONo.", "F-O No.", "F-ONo"], "strategy": "labelRight", "type": "string", "required": true },
    "poDate": { "aliases": ["DATE"], "strategy": "labelRight", "type": "date", "formats": ["DD-Mon-YY"], "twoDigitYear": "20YY", "required": true },
    "delivery": { "aliases": ["ETD"], "deliveryType": "ETD", "type": "dateOrTerm", "formats": ["DD-Mon-YY"], "termPolicy": "flag" },
    "destination": { "aliases": ["DESTINATION"], "type": "text" },
    "paymentTerms": { "aliases": ["PAYMENT"], "type": "text" },
    "specialInstructions": { "aliases": ["REMARKS"], "type": "text" }
  },
  "lineTable": {
    "layout": "variantRowsWithContinuedDescription",
    "headerAnchors": ["ItemNo.", "description", "color", "size", "Q'TY"],
    "columns": {
      "ItemNo.": "productCode",
      "description": "descriptionFragment",
      "color": "colour",
      "size": "size",
      "Q'TY/ctn": "printedPackQty",
      "Q'TY": "quantity",
      "UNIT": "uom",
      "PRICE": "unitPrice",
      "AMOUNT": "amount",
      "ctn Q'TY": "printedPackageCount"
    },
    "unitColumnMeaning": "quantityAndPrice",
    "rowRules": {
      "totalRowKeywords": ["total"],
      "stopAfterTotal": true,
      "skipBlankRows": true
    }
  },
  "normalization": {
    "thousandsSeparator": ",",
    "decimalSeparator": ".",
    "productCode": { "stripPrefix": ["#"] }
  },
  "dictionaries": {
    "colour": { "blue": "BLUE" },
    "size": { "XS": "XS", "S": "S", "M": "M", "L": "L", "LL": "XL" },
    "uom": { "/100P": "BOX100" }
  },
  "uomSource": ["column"],
  "policies": {
    "zeroQuantity": "keepAndFlag",
    "zeroPrice": "allow",
    "unknownDictionaryValue": "blocking",
    "duplicateSkuOnPo": "warn"
  },
  "validation": {
    "rowArithmetic": { "rule": "printedPackQty * printedPackageCount = quantity", "blocking": true },
    "totals": ["quantity", "printedPackageCount"],
    "skuMaster": { "blocking": true }
  }
}
```

The `LL → XL` entry, the zero-price allowance and the weight-spec handling must be confirmed by the business before this profile is approved (§27 items 6, 7, 9). The row-arithmetic expression is shown for readability; the implementation must represent it as structured data from an allowlisted set of check types, not as an evaluated expression string.

------------------------------------------------------------------------

## Appendix B — Product 2: Automation Platform (Deferred)

v0.1 §36–48 remain the reference design for the broader platform: workflow designer and engine, action catalog, scheduler and folder triggers, worker registry with capability-based dispatch, desktop (UIA) / browser / document / integration workers, credential vault, monitoring, and deployment modes A–D.

### B.1 Gate criteria before starting Product 2

- Product 1 in daily production use for at least one month.
- Success metrics (§2.2) measured and stable.
- A documented list of concrete automation needs with business owners.
- A build-vs-adopt assessment against existing tools (e.g. Power Automate Desktop, Robot Framework, n8n, Windmill), recorded with reasons.

### B.2 Design notes carried forward

- Product 1's processing pipeline should log run and step records in a shape compatible with v0.1 §37.2, so it can become the first workflow on the platform.
- Windows UI automation is better served by a .NET (e.g. FlaUI) or Python (e.g. pywinauto) worker than by a TypeScript runtime.
- Playwright workers should run on Node unless Bun compatibility is verified.
- Folder intake for Product 1 (email rule → watched folder) should follow v0.1 §38.4 safe-processing rules: file-stability check, hashing, quarantine, atomic moves, no macro execution.
- Do not build distributed infrastructure until a second machine is genuinely required.

------------------------------------------------------------------------

**End of specification — Draft 0.2**
