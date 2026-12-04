"""Export templates (versioned, immutable) and exports (§18): build rows from approved data, write the file, log it."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from po_core.export import ExportFailed, ExportLine, ExportRecord, build_table, load_template, render, template_problems
from po_core.uom.convert import Converter

from po_server import master_store
from po_server.db import now, tx
from po_server.settings import Settings
from po_server.store import Conflict, NotFound, actor, audit

WATERMARK = "TEST EXPORT - NOT APPROVED"
MAX_DOCUMENTS = 500


def _canon(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def get_template(con: sqlite3.Connection, tid: int) -> sqlite3.Row:
    r = con.execute("SELECT * FROM export_templates WHERE id = ?", (tid,)).fetchone()
    if r is None:
        raise NotFound(f"export template {tid} not found")
    return r


def create_template(con: sqlite3.Connection, data: Any, source: str | None = None) -> int:
    """Validate and store as the next version of its name; earlier versions of the name are retired."""
    probs = template_problems(data)
    if probs:
        raise Conflict(f"invalid template: {probs[0]['path']} {probs[0]['message']}")
    tpl = load_template(data)
    text = _canon(data)
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with tx(con, immediate=True):
        latest = con.execute("SELECT version, sha256 FROM export_templates WHERE name = ? ORDER BY version DESC "
                             "LIMIT 1", (tpl.name,)).fetchone()
        if latest is not None and latest["sha256"] == sha:
            raise Conflict(f"template {tpl.name} v{latest['version']} already has exactly this content")
        version = 1 if latest is None else latest["version"] + 1
        con.execute("UPDATE export_templates SET status = 'retired' WHERE name = ? AND status = 'active'",
                    (tpl.name,))
        tid = con.execute(
            "INSERT INTO export_templates (name, version, status, format, template_json, sha256, source, created_by, "
            "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (tpl.name, version, "active", tpl.format, text, sha, source, actor(), now())).lastrowid
        audit(con, "export_template.create", "export_template", tid, name=tpl.name, version=version, source=source)
    return tid


def retire_template(con: sqlite3.Connection, tid: int) -> None:
    with tx(con, immediate=True):
        r = get_template(con, tid)
        if r["status"] != "active":
            raise Conflict(f"template {r['name']} v{r['version']} is already retired")
        con.execute("UPDATE export_templates SET status = 'retired' WHERE id = ?", (tid,))
        audit(con, "export_template.retire", "export_template", tid, name=r["name"], version=r["version"])


def import_templates(con: sqlite3.Connection, folder: Path) -> tuple[list[str], list[str], list[str]]:
    """Seed templates from ``*.json`` files. A file whose content already exists (any version) is left alone."""
    added, unchanged, refused = [], [], []
    for f in sorted(folder.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            sha = hashlib.sha256(_canon(data).encode("utf-8")).hexdigest()
        except (OSError, ValueError, TypeError):
            refused.append(f.name)
            continue
        if con.execute("SELECT 1 FROM export_templates WHERE sha256 = ?", (sha,)).fetchone():
            unchanged.append(f.name)
            continue
        try:
            create_template(con, data, source=f.name)
            added.append(f.name)
        except Conflict:
            refused.append(f.name)
    return added, unchanged, refused


# ---------------------------------------------------------------------------
# Selecting and reading orders
# ---------------------------------------------------------------------------


def candidates(con: sqlite3.Connection, customer: str | None = None, approved_from: str | None = None,
               approved_to: str | None = None, limit: int = MAX_DOCUMENTS) -> list[sqlite3.Row]:
    """Approved, non-test documents matching the filter (approval date range is inclusive, YYYY-MM-DD)."""
    sql = ("SELECT d.id, d.original_name, c.code AS customer_code, x.at AS approved_at, x.actor AS approver, "
           "x.extraction_id, e.line_count, e.header_json FROM documents d JOIN customers c ON c.id = d.customer_id "
           "JOIN decisions x ON x.id = d.decision_id JOIN extractions e ON e.id = x.extraction_id "
           "WHERE d.status = 'approved' AND x.decision = 'approved' AND d.test_mode = 0")
    args: list[Any] = []
    if customer:
        sql += " AND c.code = ?"
        args.append(customer)
    if approved_from:
        sql += " AND substr(x.at, 1, 10) >= ?"
        args.append(approved_from)
    if approved_to:
        sql += " AND substr(x.at, 1, 10) <= ?"
        args.append(approved_to)
    return con.execute(sql + " ORDER BY d.id LIMIT ?", (*args, limit)).fetchall()


def _record(con: sqlite3.Connection, doc_id: int, include_unapproved: bool) -> tuple[ExportRecord, sqlite3.Row]:
    d = con.execute("SELECT d.*, c.code AS customer_code FROM documents d JOIN customers c ON c.id = d.customer_id "
                    "WHERE d.id = ?", (doc_id,)).fetchone()
    if d is None:
        raise NotFound(f"document {doc_id} not found")
    dec = None
    if d["status"] == "approved":
        dec = con.execute("SELECT * FROM decisions WHERE id = ?", (d["decision_id"],)).fetchone()
        eid = dec["extraction_id"]
    elif d["status"] == "rejected":
        raise Conflict(f"document {doc_id} was rejected and is never exported")
    elif not include_unapproved:
        raise Conflict(f"document {doc_id} is not approved ({d['status']}); only approved orders are exported "
                       "unless a test export is requested")
    elif d["current_extraction_id"] is None:
        raise Conflict(f"document {doc_id} has no extraction yet")
    else:
        eid = d["current_extraction_id"]
    e = con.execute("SELECT * FROM extractions WHERE id = ?", (eid,)).fetchone()
    prof = con.execute("SELECT version FROM customer_profiles WHERE id = ?", (e["profile_id"],)).fetchone()
    header = json.loads(e["header_json"])
    groups = {g["id"]: g.get("description") for g in json.loads(e["product_groups_json"])}
    lines = []
    for r in con.execute("SELECT * FROM order_lines WHERE extraction_id = ? ORDER BY line_no", (eid,)):
        cells = json.loads(r["cells_json"])
        lines.append(ExportLine(
            line_no=r["line_no"], key=r["line_key"], sku_key=r["sku_key"], ordered_quantity=r["ordered_quantity"],
            ordered_uom=r["ordered_uom"], product_group_description=groups.get(r["product_group_id"]),
            values={k: c.get("value") for k, c in cells.items()}))
    rec = ExportRecord(
        document_id=doc_id, source_filename=d["original_name"], customer_code=d["customer_code"],
        profile_version=prof["version"], approval_status=d["status"] + (" (test mode)" if d["test_mode"] else ""),
        approver=dec["actor"] if dec else None, approved_at=dec["at"] if dec else None,
        header={k: c.get("value") for k, c in header.get("cells", {}).items()},
        delivery_type=header.get("delivery_type"), delivery_term=header.get("delivery_term"), lines=lines)
    return rec, e


# ---------------------------------------------------------------------------
# Creating an export
# ---------------------------------------------------------------------------


class ExportProblems(Exception):
    def __init__(self, failed: ExportFailed):
        self.problems = [p.as_dict() for p in failed.problems]
        super().__init__(str(failed))


def create_export(con: sqlite3.Connection, settings: Settings, *, template_id: int, document_ids: list[int] | None,
                  filter_: dict[str, Any], include_unapproved: bool, reason: str | None) -> int:
    t = get_template(con, template_id)
    if t["status"] != "active":
        raise Conflict(f"template {t['name']} v{t['version']} is retired")
    reason = (reason or "").strip() or None
    if include_unapproved:
        if not document_ids:
            raise Conflict("a test export of unapproved orders needs the documents listed explicitly")
        if reason is None:
            raise Conflict("a test export of unapproved orders needs a reason (it is logged)")
    if document_ids is None:
        document_ids = [r["id"] for r in candidates(con, filter_.get("customer"), filter_.get("approved_from"),
                                                    filter_.get("approved_to"))]
    document_ids = list(dict.fromkeys(document_ids))
    if not document_ids:
        raise Conflict("no approved orders match the filter")
    if len(document_ids) > MAX_DOCUMENTS:
        raise Conflict(f"at most {MAX_DOCUMENTS} documents per export")
    template = load_template(json.loads(t["template_json"]))
    pairs = [_record(con, i, include_unapproved) for i in document_ids]
    convs: dict[tuple[int, str], Converter] = {}
    masters: dict[tuple[int, str], Any] = {}
    ext = {rec.document_id: e for rec, e in pairs}

    def converter_for(rec: ExportRecord) -> Converter | None:
        e = ext[rec.document_id]
        if e["master_version_id"] is None:
            return None
        key = (e["master_version_id"], e["override_ids_json"] or "[]")
        if key not in masters:  # the master data version and overrides the order was validated (and approved) with
            masters[key] = master_store.build(con, e["master_version_id"], override_ids=json.loads(key[1]))
        ck = (id(masters[key]), rec.customer_code)
        if ck not in convs:
            convs[ck] = Converter(masters[key], rec.customer_code, None)
        return convs[ck]

    try:
        table = build_table(template, [p[0] for p in pairs], converter_for,
                            watermark=WATERMARK if include_unapproved else None)
    except ExportFailed as f:
        raise ExportProblems(f) from None
    data = render(template, table)
    sha = hashlib.sha256(data).hexdigest()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    file_name = f"{template.name}_v{t['version']}_{stamp}{'_TEST' if include_unapproved else ''}.{template.format}"
    exports_dir = settings.exports_dir
    exports_dir.mkdir(parents=True, exist_ok=True)
    rel = f"exports/{stamp}_{sha[:12]}.{template.format}"
    path = settings.data_dir / rel
    created = not path.exists()
    if created:
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)
        os.chmod(path, stat.S_IREAD)  # written once, read-only afterwards
    try:
        with tx(con, immediate=True):
            xid = con.execute(
                "INSERT INTO exports (template_id, include_unapproved, reason, filter_json, document_ids_json, "
                "extraction_ids_json, row_count, file_name, storage_path, sha256, size_bytes, actor, at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (template_id, int(include_unapproved), reason, json.dumps(filter_, sort_keys=True),
                 json.dumps(document_ids), json.dumps([e["id"] for _, e in pairs]), len(table.rows), file_name, rel,
                 sha, len(data), actor(), now())).lastrowid
            audit(con, "export.create", "export", xid, template=f"{template.name} v{t['version']}",
                  documents=document_ids, rows=len(table.rows), test=include_unapproved, reason=reason)
    except BaseException:
        if not created:
            raise
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        path.unlink(missing_ok=True)
        raise
    return xid
