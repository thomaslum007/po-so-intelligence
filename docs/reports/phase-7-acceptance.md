# Phase 7 acceptance run (§23.5), 2026-12-04

Each of the 16 acceptance tests in §23.5, with the automated test or recorded evidence that shows it, or the reason it
is not met. All automated tests use synthetic data (`tests/fixtures/`), except the Globex-based core tests, which
use committed synthetic reconstructions of the benchmark. Run: `core` 247 passed, `server` 85 passed (see
§Commands).

Status key: **Met**: shown by an automated test. **Met (manual)**: shown in the running app in an earlier phase
(screenshots kept locally, not committed). **Partly met** / **Not met**: reason given.

| # | Acceptance test | Status | Evidence |
|---|---|---|---|
| 1 | Create customer and profile with aliases, layout, dictionaries and policies | Met | `server/tests/test_phase2.py::test_create_customer_and_first_version`, `test_edit_draft_with_validation_and_stale_check`; profile schema tests in `core/tests/test_profile.py` |
| 2 | Import product master with pack hierarchy; add a customer pack override | Met | `test_phase2.py::test_master_import_activate_and_browse`, `test_override_lifecycle_and_worker_cache`; `core/tests/test_masterdata.py` (12 tests), `core/tests/test_uom.py::test_customer_override_takes_precedence` |
| 3 | Process a text-based PO for each layout type A–D | **Partly met** | A (`rowPerVariant`): `test_server.py::test_upload_process_and_read_order`, Globex tests. D (`variantRowsWithContinuedDescription`): `test_extraction.py::test_layout_d_lines_and_group`, `test_layouts_more.py::test_two_row_lines_validate_end_to_end`. **B (`sizeMatrix`) and C (`grouped`) are not implemented**: a profile using them is valid, and processing raises a blocking `LAYOUT_NOT_IMPLEMENTED` with no lines (`test_unimplemented_layout_is_blocking_not_silent`). None of the customers profiled so far uses B or C; they need a real sample to build against |
| 4 | Process a scanned PO | **Partly met** | Image-only PDFs and image files are OCR'd when `PO_OCR_ENGINE=tesseract` (`test_ocr.py::test_image_only_pdf_is_ocrd_and_native_parser_flags_it`, `test_tesseract_reads_synthetic_text`); OCR'd SKUs must match master data before approval (`test_globex.py::test_ocr_*`). Measured on synthetic scans only (`phase-0-benchmarks.md`). **No real scanned customer PO is in the corpus**, and ADR-004 (OCR engine) is still proposed |
| 5 | Process a multi-page PO with repeated headers and a total row | Met | `core/tests/test_multipage.py`: 7 lines over 3 pages, with repeated page and table headers and with header-less continuation pages; page of every cell kept; a line missing from a page is caught by the printed total |
| 6 | Show evidence for any cell by clicking it | Met (manual) + Met | Every table cell carries provenance: `test_extraction.py::test_provenance_on_every_table_cell`, `test_globex.py::test_missing_evidence_flagged_when_required`. Click-to-highlight in the PDF viewer shown in the running app (Phase 3); no automated browser test |
| 7 | Detect ambiguous date, non-date delivery term, unknown UOM, unknown size, SKU not in master, zero quantity | Met | `test_normalize.py::test_ambiguous_date_lists_candidates`, `test_delivery_term_not_a_date`, `test_unknown_value_flagged_not_passed_through` (unknown size); `test_uom.py::test_unregistered_uom`; `test_globex.py::test_sku_not_in_master`, `test_zero_quantity_policy` |
| 8 | Detect a wrong-column quantity via arithmetic and totals checks (Globex case) | Met | `test_globex.py::test_wrong_column_is_caught_and_blocks`, `test_arithmetic_and_totals_pass_on_correct_reading`; `test_layouts_more.py::test_wrong_printed_total_is_caught` |
| 9 | Convert under each output policy, incl. a non-whole result under each rounding policy | Met | `test_uom.py::test_output_policies_globex_xs`, `test_largest_whole_mixed`, `test_rounding_policies`, `test_reject_is_default_and_flags`, `test_fractional_non_terminating_flagged`; `core/tests/test_export.py::test_non_whole_conversion_fails_the_whole_export_naming_the_line` |
| 10 | Correct a line, bulk-correct a dictionary value, teach a field by clicking | Met (+ manual) | `server/tests/test_review.py::test_correction_creates_a_revision_and_is_recorded`, `test_bulk_add_and_delete_in_one_revision` (the UI's "apply to the other rows with the same value" sends one such batch; shown in the app in Phase 3); `server/tests/test_learning.py::test_teach_by_clicking`, `core/tests/test_learning.py::test_teach_suggests_alias_or_region` |
| 11 | Approve; confirm conversion snapshot; change master data afterwards; approved order unchanged | Met | `test_review.py::test_approval_rules_and_snapshot`; `server/tests/test_export.py::test_export_uses_master_data_recorded_at_approval` (a new master version is activated after approval; the export still uses the snapshot) |
| 12 | Export with two different templates (as-ordered and cartons) | Met | `server/tests/test_export.py::test_approved_order_exports_to_csv_and_is_logged` (as ordered), `test_largest_whole_pack_splits_rows_in_xlsx` (packs); `core/tests/test_export.py::test_base_policy_converts_with_exact_arithmetic`. The real ERP/warehouse layouts are §27 #5 (open); the seed templates are examples |
| 13 | Suggestion from corrections, not auto-applied; approve into a new version; regression; roll back | Met | `server/tests/test_learning.py::test_correction_to_approved_version_via_regression_and_rollback`, `test_regressions_must_be_explained_and_runs_go_stale`, `test_reject_suggestion_needs_reason_and_stays_rejected` |
| 14 | Bootstrap a draft profile for a new customer from samples | Met (fake model in CI; real model on synthetic samples) | `server/tests/test_llm.py::test_bootstrap_creates_a_draft`, `core/tests/test_llm.py::test_bootstrap`. Qwen3 4B produced a valid draft from synthetic samples in 15–30 s (Phase 6). A bootstrapped draft still needs review, a regression run and approval |
| 15 | Core processing works offline | Met (automated); manual check open | `server/tests/test_hardening.py::test_full_flow_offline`: upload → process → correct → approve → export with every non-loopback connection and DNS lookup blocked (server and worker in one process in the test). The manual run with the network adapter disabled (checklist in `docs/INSTALL.md`) has not been done on the target PC yet |
| 16 | Prompt-injection text in a PO does not alter instructions, permissions or values | Met | `core/tests/test_injection.py` (6 tests, a model that obeys the injection), real-model run recorded in `docs/SECURITY.md` §2 |

## Summary

- Met: 1, 2, 5, 7, 8, 9, 11, 12, 13, 16 (automated); 6, 10, 14, 15 met with a manual or real-model part as noted.
- Partly met: **3** (layouts B and C not implemented), **4** (no real scanned PO; OCR engine decision open).
- Golden-corpus accuracy against §2.2 targets is a §26 item, not a §23.5 test; it is not met (no verified truth
  files). See `docs/DOD.md`.

## Commands

```powershell
cd core;   ..\.venv\Scripts\python -m pytest     # 247 passed
cd server; ..\.venv\Scripts\python -m pytest     # 85 passed
..\.venv\Scripts\ruff check core server
```
