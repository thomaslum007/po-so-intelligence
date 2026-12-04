-- Phase 5: regression corpus and runs (§23.1, §23.3, §8.1), suggestions (§17), teach by clicking (§16.4).

-- Ground truth per stored document (§23.1). Entries are immutable; retiring one and adding another is how the
-- corpus changes (each run records exactly which entries it used).
CREATE TABLE regression_corpus (
    id            INTEGER PRIMARY KEY,
    customer_id   INTEGER NOT NULL REFERENCES customers(id),
    document_id   INTEGER NOT NULL REFERENCES documents(id),
    truth_json    TEXT NOT NULL,
    truth_sha256  TEXT NOT NULL,
    truth_status  TEXT NOT NULL CHECK (truth_status IN ('draft', 'verified')),
    source        TEXT NOT NULL CHECK (source IN ('approvedOrder', 'truthFile')),
    status        TEXT NOT NULL CHECK (status IN ('active', 'retired')),
    note          TEXT,
    added_by      TEXT NOT NULL,
    added_at      TEXT NOT NULL,
    retired_by    TEXT,
    retired_at    TEXT
);
CREATE UNIQUE INDEX regression_corpus_one_active ON regression_corpus (document_id) WHERE status = 'active';
CREATE TRIGGER regression_corpus_immutable BEFORE UPDATE OF customer_id, document_id, truth_json, truth_sha256, truth_status, source ON regression_corpus BEGIN SELECT RAISE(ABORT, 'corpus entries are immutable; retire and add a new one'); END;

-- One run of a profile version (exact content hash) over the corpus, with the active approved version as baseline.
CREATE TABLE regression_runs (
    id                   INTEGER PRIMARY KEY,
    customer_id          INTEGER NOT NULL REFERENCES customers(id),
    profile_id           INTEGER NOT NULL REFERENCES customer_profiles(id),
    profile_sha256       TEXT NOT NULL,
    baseline_profile_id  INTEGER REFERENCES customer_profiles(id),
    master_version_id    INTEGER REFERENCES master_versions(id),
    corpus_json          TEXT NOT NULL,
    corpus_fingerprint   TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    requested_by         TEXT NOT NULL,
    requested_at         TEXT NOT NULL,
    started_at           TEXT,
    finished_at          TEXT,
    worker_pid           INTEGER,
    error                TEXT,
    summary_json         TEXT,
    results_json         TEXT
);
CREATE INDEX regression_runs_profile ON regression_runs (profile_id, id);
CREATE INDEX regression_runs_status ON regression_runs (status, id);

-- §8.1 "no unexplained regressions": a reason per regression, by whom and when.
CREATE TABLE regression_explanations (
    id        INTEGER PRIMARY KEY,
    run_id    INTEGER NOT NULL REFERENCES regression_runs(id),
    item_key  TEXT NOT NULL,
    reason    TEXT NOT NULL,
    actor     TEXT NOT NULL,
    at        TEXT NOT NULL,
    UNIQUE (run_id, item_key)
);

-- §17: proposed profile changes. Never applied automatically.
CREATE TABLE rule_suggestions (
    id                 INTEGER PRIMARY KEY,
    customer_id        INTEGER NOT NULL REFERENCES customers(id),
    kind               TEXT NOT NULL CHECK (kind IN ('dictionaryEntry', 'headerAlias', 'headerRegion')),
    target             TEXT NOT NULL,
    key                TEXT,
    value_json         TEXT NOT NULL,
    replaces_json      TEXT NOT NULL,
    fingerprint        TEXT NOT NULL,
    description        TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('open', 'approved', 'rejected')),
    created_at         TEXT NOT NULL,
    decided_by         TEXT,
    decided_at         TEXT,
    decision_reason    TEXT,
    result_profile_id  INTEGER REFERENCES customer_profiles(id)
);
CREATE INDEX rule_suggestions_customer ON rule_suggestions (customer_id, status);
CREATE INDEX rule_suggestions_fingerprint ON rule_suggestions (customer_id, fingerprint);

CREATE TABLE suggestion_evidence (
    id             INTEGER PRIMARY KEY,
    suggestion_id  INTEGER NOT NULL REFERENCES rule_suggestions(id),
    document_id    INTEGER NOT NULL REFERENCES documents(id),
    extraction_id  INTEGER REFERENCES extractions(id),
    source         TEXT NOT NULL CHECK (source IN ('approval', 'teach')),
    detail_json    TEXT NOT NULL,
    actor          TEXT NOT NULL,
    at             TEXT NOT NULL
);
CREATE INDEX suggestion_evidence_suggestion ON suggestion_evidence (suggestion_id);
