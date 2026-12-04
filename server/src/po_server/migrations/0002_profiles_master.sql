-- Phase 2: profile lifecycle (§8.1) and versioned master data (§12, §14, §21).

-- Profile lifecycle. Status values are po_core ProfileStatus: draft, testing, pendingApproval, approved, retired.
ALTER TABLE customers ADD COLUMN active_profile_id INTEGER REFERENCES customer_profiles(id);
ALTER TABLE customer_profiles ADD COLUMN based_on_id INTEGER REFERENCES customer_profiles(id);
ALTER TABLE customer_profiles ADD COLUMN created_by TEXT;
ALTER TABLE customer_profiles ADD COLUMN updated_at TEXT;
ALTER TABLE customer_profiles ADD COLUMN approved_by TEXT;
ALTER TABLE customer_profiles ADD COLUMN approved_at TEXT;
ALTER TABLE customer_profiles ADD COLUMN retired_at TEXT;
ALTER TABLE customer_profiles ADD COLUMN note TEXT;

-- Defence in depth for §25 rule 9: the content of an approved or retired profile version never changes.
CREATE TRIGGER customer_profiles_immutable BEFORE UPDATE OF profile_json, sha256, version, customer_id ON customer_profiles WHEN OLD.status IN ('approved', 'retired') BEGIN SELECT RAISE(ABORT, 'approved and retired profile versions are immutable'); END;

-- Master data: one row per import. Only 'draft' versions (no errors) can be activated; exactly one is 'active'.
CREATE TABLE master_versions (
    id             INTEGER PRIMARY KEY,
    status         TEXT NOT NULL CHECK (status IN ('draft', 'invalid', 'active', 'retired')),
    source_name    TEXT NOT NULL,
    sha256         TEXT NOT NULL,
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    activated_by   TEXT,
    activated_at   TEXT,
    retired_at     TEXT,
    counts_json    TEXT NOT NULL,
    problems_json  TEXT NOT NULL
);
CREATE UNIQUE INDEX master_versions_one_active ON master_versions (status) WHERE status = 'active';

CREATE TABLE master_uoms (
    version_id   INTEGER NOT NULL REFERENCES master_versions(id),
    code         TEXT NOT NULL,
    category     TEXT NOT NULL,
    description  TEXT NOT NULL,
    is_base      INTEGER NOT NULL,
    PRIMARY KEY (version_id, code)
);

CREATE TABLE master_products (
    version_id   INTEGER NOT NULL REFERENCES master_versions(id),
    code         TEXT NOT NULL,
    type         TEXT,
    description  TEXT NOT NULL,
    PRIMARY KEY (version_id, code)
);

CREATE TABLE master_variants (
    version_id         INTEGER NOT NULL REFERENCES master_versions(id),
    sku_key            TEXT NOT NULL,
    product_code       TEXT NOT NULL,
    colour             TEXT,
    size               TEXT,
    sellable_uoms_json TEXT NOT NULL,
    PRIMARY KEY (version_id, sku_key)
);
CREATE INDEX master_variants_product ON master_variants (version_id, product_code);

CREATE TABLE master_pack_levels (
    id              INTEGER PRIMARY KEY,
    version_id      INTEGER NOT NULL REFERENCES master_versions(id),
    item            TEXT NOT NULL,
    from_uom        TEXT NOT NULL,
    to_uom          TEXT NOT NULL,
    factor          TEXT NOT NULL,                -- exact decimal as text
    level_version   INTEGER NOT NULL,
    effective_from  TEXT,
    effective_to    TEXT
);
CREATE INDEX master_pack_levels_item ON master_pack_levels (version_id, item);

-- §12.3 customer pack overrides: created per customer, need approval, never edited (retire and create anew).
CREATE TABLE customer_pack_overrides (
    id              INTEGER PRIMARY KEY,
    customer_id     INTEGER NOT NULL REFERENCES customers(id),
    item            TEXT NOT NULL,
    from_uom        TEXT NOT NULL,
    to_uom          TEXT NOT NULL,
    factor          TEXT NOT NULL,
    level_version   INTEGER NOT NULL,
    effective_from  TEXT,
    effective_to    TEXT,
    status          TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'retired')),
    reason          TEXT,
    created_by      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    approved_by     TEXT,
    approved_at     TEXT,
    retired_at      TEXT
);
CREATE INDEX customer_pack_overrides_customer ON customer_pack_overrides (customer_id, status);

-- Which master data an extraction was validated against (the full conversion snapshot is taken at approval, §12.6).
ALTER TABLE extractions ADD COLUMN master_version_id INTEGER REFERENCES master_versions(id);
ALTER TABLE extractions ADD COLUMN override_ids_json TEXT;

CREATE INDEX audit_events_entity ON audit_events (entity, entity_id);
