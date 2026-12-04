-- Phase 6: local LLM assistance (§10.2 fallback proposals, §8.4 bootstrapping, §15 explanations). Off by default.

-- One request to the local model, run by the worker. input_json holds what was asked (ids, page), never document
-- text; output_json holds the checked proposal / explanation / bootstrap result.
CREATE TABLE llm_jobs (
    id                 INTEGER PRIMARY KEY,
    kind               TEXT NOT NULL CHECK (kind IN ('fallback', 'bootstrap', 'explain')),
    customer_id        INTEGER NOT NULL REFERENCES customers(id),
    document_id        INTEGER REFERENCES documents(id),
    extraction_id      INTEGER REFERENCES extractions(id),
    input_json         TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    model              TEXT,
    requested_by       TEXT NOT NULL,
    requested_at       TEXT NOT NULL,
    started_at         TEXT,
    finished_at        TEXT,
    worker_pid         INTEGER,
    seconds            REAL,
    output_json        TEXT,
    error              TEXT,
    result_profile_id  INTEGER REFERENCES customer_profiles(id)
);
CREATE INDEX llm_jobs_status ON llm_jobs (status, id);
CREATE INDEX llm_jobs_document ON llm_jobs (document_id, id);

-- Corrections whose text came from an applied LLM proposal (§17.1 provenance: the reviewer applied it, the LLM
-- supplied the document text, the evidence check located it on the page).
ALTER TABLE corrections ADD COLUMN source TEXT NOT NULL DEFAULT 'reviewer' CHECK (source IN ('reviewer', 'llm'));
ALTER TABLE corrections ADD COLUMN llm_job_id INTEGER REFERENCES llm_jobs(id);
ALTER TABLE corrections ADD COLUMN provenance_json TEXT;

-- A proposal applied to an order, with the disagreements found when reconciling it (they block approval until a
-- reviewer acknowledges them).
CREATE TABLE llm_applications (
    id                     INTEGER PRIMARY KEY,
    job_id                 INTEGER NOT NULL REFERENCES llm_jobs(id),
    document_id            INTEGER NOT NULL REFERENCES documents(id),
    root_extraction_id     INTEGER NOT NULL REFERENCES extractions(id),
    made_on_extraction_id  INTEGER NOT NULL REFERENCES extractions(id),
    result_extraction_id   INTEGER NOT NULL REFERENCES extractions(id),
    applied_header         INTEGER NOT NULL,
    applied_lines          INTEGER NOT NULL,
    disagreements_json     TEXT NOT NULL,
    reason                 TEXT,
    actor                  TEXT NOT NULL,
    at                     TEXT NOT NULL
);
CREATE INDEX llm_applications_root ON llm_applications (root_extraction_id, id);

-- Sample POs uploaded to bootstrap a new customer's profile (§8.4). Stored like documents, not processed.
CREATE TABLE bootstrap_samples (
    id             INTEGER PRIMARY KEY,
    customer_id    INTEGER NOT NULL REFERENCES customers(id),
    sha256         TEXT NOT NULL,
    original_name  TEXT NOT NULL,
    storage_path   TEXT NOT NULL,
    size_bytes     INTEGER NOT NULL,
    uploaded_by    TEXT NOT NULL,
    uploaded_at    TEXT NOT NULL,
    UNIQUE (customer_id, sha256)
);
