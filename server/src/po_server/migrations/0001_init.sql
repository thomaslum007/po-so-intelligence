-- Phase 1 schema (ADR-005). Forward-only: never edit an applied migration, add a new one.
-- Timestamps are ISO-8601 UTC text. Quantities and prices are decimal TEXT, never REAL (§25 rule 5).

CREATE TABLE customers (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    name        TEXT,
    created_at  TEXT NOT NULL
);

-- Imported profile versions. Immutable: a (customer, version) pair never changes content (§25 rule 9).
CREATE TABLE customer_profiles (
    id            INTEGER PRIMARY KEY,
    customer_id   INTEGER NOT NULL REFERENCES customers(id),
    version       INTEGER NOT NULL,
    status        TEXT NOT NULL,
    sha256        TEXT NOT NULL,
    profile_json  TEXT NOT NULL,
    source        TEXT,
    imported_at   TEXT NOT NULL,
    UNIQUE (customer_id, version)
);

-- §16.5 statuses. approved/rejected arrive in Phase 3.
CREATE TABLE documents (
    id                     INTEGER PRIMARY KEY,
    sha256                 TEXT NOT NULL,
    original_name          TEXT NOT NULL,
    content_type           TEXT NOT NULL,
    size_bytes             INTEGER NOT NULL,
    storage_path           TEXT NOT NULL,          -- relative to the data directory
    customer_id            INTEGER NOT NULL REFERENCES customers(id),
    profile_id             INTEGER NOT NULL REFERENCES customer_profiles(id),
    test_mode              INTEGER NOT NULL DEFAULT 0,
    status                 TEXT NOT NULL CHECK (status IN ('uploaded', 'queued', 'processing', 'pending_review',
                               'exception', 'approved', 'rejected', 'failed', 'cancelled')),
    uploaded_by            TEXT NOT NULL,
    uploaded_at            TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    current_extraction_id  INTEGER,
    error                  TEXT
);
CREATE INDEX documents_sha256 ON documents (sha256);
CREATE INDEX documents_status ON documents (status);

CREATE TABLE processing_tasks (
    id                INTEGER PRIMARY KEY,
    document_id       INTEGER NOT NULL REFERENCES documents(id),
    kind              TEXT NOT NULL CHECK (kind IN ('extract')),
    status            TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    attempts          INTEGER NOT NULL DEFAULT 0,
    max_attempts      INTEGER NOT NULL,
    cancel_requested  INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT,
    worker_pid        INTEGER,
    error             TEXT
);
CREATE INDEX processing_tasks_status ON processing_tasks (status, id);

-- One row per processing run. Never updated after it is written.
CREATE TABLE extractions (
    id                   INTEGER PRIMARY KEY,
    document_id          INTEGER NOT NULL REFERENCES documents(id),
    task_id              INTEGER REFERENCES processing_tasks(id),
    profile_id           INTEGER NOT NULL REFERENCES customer_profiles(id),
    created_at           TEXT NOT NULL,
    core_version         TEXT NOT NULL,
    parser               TEXT NOT NULL,
    test_mode            INTEGER NOT NULL,
    seconds              REAL NOT NULL,           -- timing only, not business data
    line_count           INTEGER NOT NULL,
    issue_count          INTEGER NOT NULL,
    blocking_count       INTEGER NOT NULL,
    header_json          TEXT NOT NULL,           -- OrderHeader: cells with raw/normalized/rule/provenance
    product_groups_json  TEXT NOT NULL,
    comments_json        TEXT NOT NULL
);
CREATE INDEX extractions_document ON extractions (document_id);

CREATE TABLE document_pages (
    id                INTEGER PRIMARY KEY,
    extraction_id     INTEGER NOT NULL REFERENCES extractions(id),
    page_no           INTEGER NOT NULL,
    width             REAL NOT NULL,              -- PDF points
    height            REAL NOT NULL,
    rotation          INTEGER NOT NULL,
    word_count        INTEGER NOT NULL,
    text_layer        TEXT NOT NULL,
    text_layer_reasons_json TEXT NOT NULL,
    ocr_words         INTEGER NOT NULL,
    deskew_degrees    REAL NOT NULL,
    UNIQUE (extraction_id, page_no)
);

-- Line items are first-class rows (§25 rule 1). Quantity and UOM are stored as a pair (rule 2).
CREATE TABLE order_lines (
    id                 INTEGER PRIMARY KEY,
    extraction_id      INTEGER NOT NULL REFERENCES extractions(id),
    line_no            INTEGER NOT NULL,
    source_row         INTEGER,
    product_group_id   TEXT,
    sku_key            TEXT,
    product_code       TEXT,
    colour             TEXT,
    size               TEXT,
    ordered_quantity   TEXT,
    ordered_uom        TEXT,
    base_quantity      TEXT,
    base_uom           TEXT,
    cells_json         TEXT NOT NULL,             -- every cell: raw, value, rule, problems, provenance
    conversion_json    TEXT,
    UNIQUE (extraction_id, line_no)
);

CREATE TABLE validation_issues (
    id                  INTEGER PRIMARY KEY,
    extraction_id       INTEGER NOT NULL REFERENCES extractions(id),
    seq                 INTEGER NOT NULL,
    code                TEXT NOT NULL,
    severity            TEXT NOT NULL,
    blocking            INTEGER NOT NULL,
    message             TEXT NOT NULL,
    field               TEXT,
    line_no             INTEGER,
    evidence_json       TEXT NOT NULL,
    recommended_action  TEXT,
    UNIQUE (extraction_id, seq)
);

CREATE TABLE audit_events (
    id           INTEGER PRIMARY KEY,
    at           TEXT NOT NULL,
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    entity       TEXT NOT NULL,
    entity_id    INTEGER,
    detail_json  TEXT NOT NULL
);

CREATE TABLE app_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
