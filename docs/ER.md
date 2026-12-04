# Database schema

SQLite, created by `server/src/po_server/migrations/` (forward-only, ADR-005). Phase 1 tables first; Phase 2–6 additions below.

```mermaid
erDiagram
    customers ||--o{ customer_profiles : "has versions"
    customers ||--o{ documents : "selected at upload"
    customer_profiles ||--o{ documents : "applied"
    documents ||--o{ processing_tasks : "queued as"
    documents ||--o{ extractions : "one per processing run"
    processing_tasks |o--o| extractions : "produced"
    customer_profiles ||--o{ extractions : "used"
    extractions ||--o{ document_pages : "pages"
    extractions ||--o{ order_lines : "lines"
    extractions ||--o{ validation_issues : "issues"

    customers {
        int id PK
        text code UK
        text name
    }
    customer_profiles {
        int id PK
        int customer_id FK
        int version
        text status
        text sha256
        text profile_json
    }
    documents {
        int id PK
        text sha256
        text original_name
        text storage_path
        int customer_id FK
        int profile_id FK
        int test_mode
        text status
        int current_extraction_id
    }
    processing_tasks {
        int id PK
        int document_id FK
        text status
        int attempts
        int cancel_requested
        text error
    }
    extractions {
        int id PK
        int document_id FK
        int task_id FK
        int profile_id FK
        text parser
        text header_json
        int line_count
        int blocking_count
    }
    document_pages {
        int id PK
        int extraction_id FK
        int page_no
        text text_layer
        int ocr_words
    }
    order_lines {
        int id PK
        int extraction_id FK
        int line_no
        text sku_key
        text ordered_quantity
        text ordered_uom
        text base_quantity
        text cells_json
    }
    validation_issues {
        int id PK
        int extraction_id FK
        int seq
        text code
        text severity
        int blocking
        int line_no
    }
```

Not shown: `audit_events` (who did what, when), `app_settings`, `schema_migrations`.

**Rules the schema enforces or relies on**
- Extractions, their lines, pages and issues are written once and never updated (§25 rules 3 and 9);
  `documents.current_extraction_id` points to the latest.
- Quantities are decimal text, never REAL (§25 rule 5); ordered quantity and UOM sit side by side (rule 2).
- Every cell in `order_lines.cells_json` and `extractions.header_json` keeps raw value, normalized value, rule,
  problems and provenance (page, bbox, method).
- A profile `(customer, version)` is immutable: re-importing different content is refused.
- Stored originals are named by SHA-256 and set read-only; the uploaded name is metadata only.

## Phases 2 and 3 additions (migrations 0002, 0003)

```mermaid
erDiagram
    customers |o--o| customer_profiles : "active_profile_id"
    master_versions ||--o{ master_uoms : ""
    master_versions ||--o{ master_products : ""
    master_versions ||--o{ master_variants : ""
    master_versions ||--o{ master_pack_levels : ""
    customers ||--o{ customer_pack_overrides : "draft / approved / retired"
    master_versions |o--o{ extractions : "validated against"
    extractions |o--o{ extractions : "parent (review revision)"
    extractions ||--o{ corrections : "root the corrections apply to"
    documents ||--o{ corrections : ""
    documents |o--o| decisions : "approved / rejected"
    extractions ||--o{ decisions : "the exact revision decided"

    extractions {
        text kind "process | review"
        int parent_extraction_id FK
        int root_extraction_id FK
        text raw_json "extraction output that corrections replay on"
        int master_version_id FK
        text override_ids_json
        text reconciliation_json
    }
    corrections {
        int id PK
        text op "setHeader | setLine | addLine | deleteLine | ackIssue"
        text line_key
        text field
        text old_raw
        text new_raw
        text reason
        text actor
        int result_extraction_id FK
    }
    decisions {
        int id PK
        int document_id FK
        int extraction_id FK
        text decision "approved | rejected"
        text reason
        text overridden_issues_json
        text snapshot_json "conversion snapshot, section 12.6"
    }
```

- A correction never edits stored data: a batch of corrections creates a new `review` extraction, rebuilt from the
  root extraction's `raw_json` plus all corrections on that root, with the root's profile and master data.
- Triggers: approved/retired profile content is immutable; an approved/rejected document cannot change status or
  point at another extraction.

## Phase 4 additions (migration 0004)

```mermaid
erDiagram
    export_templates ||--o{ exports : "template version used"
    exports }o--o{ documents : "document_ids_json"
    exports }o--o{ extractions : "extraction_ids_json (the approved revisions)"

    export_templates {
        int id PK
        text name
        int version "UNIQUE (name, version)"
        text status "active | retired"
        text format "csv | xlsx | json"
        text template_json "immutable (trigger)"
        text sha256
    }
    exports {
        int id PK
        int template_id FK
        int include_unapproved "test export: watermarked"
        text reason
        text filter_json
        int row_count
        text storage_path "data/exports, read-only file"
        text sha256
        text actor
        text at
    }
```

- `exports` is append-only (update and delete triggers). The file is written once and made read-only.

## Phase 5 additions (migration 0005)

```mermaid
erDiagram
    customers ||--o{ regression_corpus : ""
    documents ||--o{ regression_corpus : "one active entry per document"
    customer_profiles ||--o{ regression_runs : "version run (content hash)"
    regression_runs ||--o{ regression_explanations : "one per explained regression"
    customers ||--o{ rule_suggestions : ""
    rule_suggestions ||--o{ suggestion_evidence : "examples"
    rule_suggestions |o--o| customer_profiles : "result_profile_id (draft created)"

    regression_corpus {
        int id PK
        text truth_json "ground truth, immutable (trigger)"
        text truth_status "draft | verified"
        text source "approvedOrder | truthFile"
        text status "active | retired"
    }
    regression_runs {
        int id PK
        text profile_sha256 "content that was run"
        int baseline_profile_id FK "active approved version"
        int master_version_id FK
        text corpus_fingerprint "which entries"
        text status "queued | running | done | failed"
        text summary_json
        text results_json "per document: metrics, regressions, improvements"
    }
    rule_suggestions {
        int id PK
        text kind "dictionaryEntry | headerAlias | headerRegion"
        text target
        text key
        text value_json
        text fingerprint "groups the same change"
        text status "open | approved | rejected"
    }
```

## Phase 6 additions (migration 0006)

```mermaid
erDiagram
    customers ||--o{ llm_jobs : ""
    documents ||--o{ llm_jobs : "fallback / explain"
    llm_jobs ||--o{ llm_applications : "a proposal applied to an order"
    llm_jobs ||--o{ corrections : "llm_job_id (source = llm)"
    llm_jobs |o--o| customer_profiles : "result_profile_id (bootstrap draft)"
    customers ||--o{ bootstrap_samples : ""

    llm_jobs {
        int id PK
        text kind "fallback | bootstrap | explain"
        text input_json "ids and page numbers only, never document text"
        text status "queued | running | done | failed"
        text model
        text output_json "checked proposal, explanation or bootstrap result"
    }
    llm_applications {
        int id PK
        int job_id FK
        int result_extraction_id FK "revision it produced"
        text disagreements_json "become a blocking LLM_RECONCILIATION issue"
    }
    corrections {
        text source "reviewer | llm (new)"
        int llm_job_id FK "new"
        text provenance_json "where the evidence check found the text (new)"
    }
    bootstrap_samples {
        int id PK
        text sha256 "stored like documents, not processed"
    }
```
