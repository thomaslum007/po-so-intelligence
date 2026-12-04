-- Phase 4: export templates and the export log (§18).

-- Destination templates. A (name, version) pair never changes content; a change is a new version. Creating a new
-- version retires the earlier ones of that name; only active templates can be used.
CREATE TABLE export_templates (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    version        INTEGER NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('active', 'retired')),
    format         TEXT NOT NULL,
    template_json  TEXT NOT NULL,
    sha256         TEXT NOT NULL,
    source         TEXT,
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    UNIQUE (name, version)
);
CREATE TRIGGER export_templates_immutable BEFORE UPDATE OF name, version, format, template_json, sha256 ON export_templates BEGIN SELECT RAISE(ABORT, 'export template content is immutable; create a new version'); END;

-- §18.3: every export is logged with template, filter, record ids and user. Rows and files are never changed.
CREATE TABLE exports (
    id                  INTEGER PRIMARY KEY,
    template_id         INTEGER NOT NULL REFERENCES export_templates(id),
    include_unapproved  INTEGER NOT NULL,
    reason              TEXT,
    filter_json         TEXT NOT NULL,
    document_ids_json   TEXT NOT NULL,
    extraction_ids_json TEXT NOT NULL,
    row_count           INTEGER NOT NULL,
    file_name           TEXT NOT NULL,
    storage_path        TEXT NOT NULL,
    sha256              TEXT NOT NULL,
    size_bytes          INTEGER NOT NULL,
    actor               TEXT NOT NULL,
    at                  TEXT NOT NULL
);
CREATE TRIGGER exports_no_update BEFORE UPDATE ON exports BEGIN SELECT RAISE(ABORT, 'the export log is append-only'); END;
CREATE TRIGGER exports_no_delete BEFORE DELETE ON exports BEGIN SELECT RAISE(ABORT, 'the export log is append-only'); END;
