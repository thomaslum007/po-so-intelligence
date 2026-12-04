-- Phase 3: review, corrections and approval (§16, §17.1, §12.6).

-- Extractions: 'process' = read from the document by the worker; 'review' = rebuilt from the parent's raw
-- extraction plus reviewer corrections. raw_json is the extraction layer's output that corrections apply to.
ALTER TABLE extractions ADD COLUMN kind TEXT NOT NULL DEFAULT 'process' CHECK (kind IN ('process', 'review'));
ALTER TABLE extractions ADD COLUMN parent_extraction_id INTEGER REFERENCES extractions(id);
ALTER TABLE extractions ADD COLUMN root_extraction_id INTEGER REFERENCES extractions(id);
ALTER TABLE extractions ADD COLUMN raw_json TEXT;
ALTER TABLE extractions ADD COLUMN reconciliation_json TEXT;

ALTER TABLE order_lines ADD COLUMN line_key TEXT;

-- Every correction (§17.1): what changed, from what, by whom, when, why, and which revision it produced.
CREATE TABLE corrections (
    id                    INTEGER PRIMARY KEY,
    document_id           INTEGER NOT NULL REFERENCES documents(id),
    root_extraction_id    INTEGER NOT NULL REFERENCES extractions(id),
    made_on_extraction_id INTEGER NOT NULL REFERENCES extractions(id),
    result_extraction_id  INTEGER NOT NULL REFERENCES extractions(id),
    op                    TEXT NOT NULL CHECK (op IN ('setHeader', 'setLine', 'addLine', 'deleteLine', 'ackIssue')),
    line_key              TEXT,
    field                 TEXT,
    after_key             TEXT,
    old_raw               TEXT,
    old_value_json        TEXT,
    new_raw               TEXT,
    reason                TEXT,
    actor                 TEXT NOT NULL,
    at                    TEXT NOT NULL
);
CREATE INDEX corrections_root ON corrections (root_extraction_id, id);
CREATE INDEX corrections_document ON corrections (document_id, id);

-- Approval and rejection decisions. An approval stores the conversion snapshot (§12.6).
CREATE TABLE decisions (
    id                     INTEGER PRIMARY KEY,
    document_id            INTEGER NOT NULL REFERENCES documents(id),
    extraction_id          INTEGER NOT NULL REFERENCES extractions(id),
    decision               TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    actor                  TEXT NOT NULL,
    at                     TEXT NOT NULL,
    reason                 TEXT,
    overridden_issues_json TEXT NOT NULL,
    snapshot_json          TEXT
);
CREATE UNIQUE INDEX decisions_one_per_document ON decisions (document_id);

ALTER TABLE documents ADD COLUMN decision_id INTEGER REFERENCES decisions(id);

-- §25 rule 9: an approved order's data never changes. Extractions, lines and issues are insert-only anyway; this
-- stops a decided document from pointing at a different extraction.
CREATE TRIGGER documents_decided_immutable BEFORE UPDATE OF current_extraction_id, status ON documents WHEN OLD.status IN ('approved', 'rejected') BEGIN SELECT RAISE(ABORT, 'approved and rejected documents are immutable'); END;
