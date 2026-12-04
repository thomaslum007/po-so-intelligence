"""Data access: customers/profiles, document storage, tasks, extractions. Plain SQL (ADR-005)."""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from po_server.db import now, tx
from po_server.settings import Settings

log = logging.getLogger("po_server")

DOC_STATUSES_ACTIVE = ("queued", "processing")


class Conflict(Exception):
    """A request that conflicts with stored state (e.g. changing an immutable profile version)."""


class NotFound(Exception):
    pass


def actor() -> str:
    """Single-workstation mode (§4 Mode A) has no login; the OS user is the actor."""
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def audit(con: sqlite3.Connection, action: str, entity: str, entity_id: int | None, **detail: Any) -> None:
    con.execute("INSERT INTO audit_events (at, actor, action, entity, entity_id, detail_json) VALUES (?,?,?,?,?,?)",
                (now(), actor(), action, entity, entity_id, json.dumps(detail, default=str)))


# ---------------------------------------------------------------------------
# Customers and profiles
# ---------------------------------------------------------------------------


@dataclass
class ImportResult:
    added: list[str]
    unchanged: list[str]
    refused: list[str]


def import_profiles(con: sqlite3.Connection, profiles_dir: Path) -> ImportResult:
    """Import ``<dir>/<CUSTOMER>/v<N>.json``. A stored version whose content differs is refused (immutable)."""
    from po_core.profiles.loader import validate_profile_data

    res = ImportResult([], [], [])
    for f in sorted(profiles_dir.glob("*/v*.json")):
        label = f"{f.parent.name}/{f.name}"
        try:
            raw = f.read_bytes()
            data = json.loads(raw)
            prof = validate_profile_data(data)
        except Exception as e:  # invalid profile: report, never half-import
            res.refused.append(f"{label}: invalid ({type(e).__name__})")
            log.warning("profile %s refused: invalid (%s)", label, type(e).__name__)
            continue
        sha = hashlib.sha256(raw).hexdigest()
        with tx(con, immediate=True):
            cust = con.execute("SELECT id FROM customers WHERE code = ?", (prof.customer_code,)).fetchone()
            if cust is None:
                cid = con.execute("INSERT INTO customers (code, name, created_at) VALUES (?,?,?)",
                                  (prof.customer_code, prof.customer_name, now())).lastrowid
                audit(con, "customer.create", "customer", cid, code=prof.customer_code)
            else:
                cid = cust["id"]
            row = con.execute("SELECT sha256 FROM customer_profiles WHERE customer_id = ? AND version = ?",
                              (cid, prof.profile_version)).fetchone()
            if row is None:
                pid = con.execute(
                    "INSERT INTO customer_profiles (customer_id, version, status, sha256, profile_json, source, "
                    "imported_at, created_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (cid, prof.profile_version, "draft", sha, raw.decode("utf-8"), label, now(), actor(),
                     now())).lastrowid
                # A file is never approved by being imported: approval happens in the app, with an audit trail (§8.1)
                audit(con, "profile.import", "customer_profile", pid, file=label, sha256=sha,
                      file_status=str(prof.status))
                res.added.append(label)
            elif row["sha256"] == sha:
                res.unchanged.append(label)
            else:
                res.refused.append(f"{label}: version {prof.profile_version} already imported with different "
                                   "content (create a new version instead)")
                log.warning("profile %s refused: immutable version changed", label)
    return res


def latest_profile(con: sqlite3.Connection, customer_code: str) -> sqlite3.Row:
    row = con.execute(
        "SELECT p.* FROM customer_profiles p JOIN customers c ON c.id = p.customer_id WHERE c.code = ? "
        "ORDER BY p.version DESC LIMIT 1", (customer_code,)).fetchone()
    if row is None:
        raise NotFound(f"no profile for customer {customer_code!r}")
    return row


# ---------------------------------------------------------------------------
# Document storage (content-addressed, read-only)
# ---------------------------------------------------------------------------

_EXT = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/tiff": ".tif"}


def store_original(settings: Settings, tmp_file: Path, sha256: str, content_type: str) -> str:
    """Move an inspected upload into ``documents/<sha[:2]>/<sha><ext>``. The path comes only from the hash, never
    from the uploaded name. Returns the path relative to the data directory."""
    rel = Path("documents") / sha256[:2] / f"{sha256}{_EXT[content_type]}"
    dest = settings.data_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        tmp_file.unlink(missing_ok=True)  # identical content already stored
    else:
        shutil.move(str(tmp_file), dest)
        os.chmod(dest, stat.S_IREAD)  # originals are never overwritten (§19, §25 rule 3)
    return rel.as_posix()


def profile_for_upload(con: sqlite3.Connection, customer_code: str, test_mode: bool,
                       profile_id: int | None = None) -> sqlite3.Row:
    """§8.1: production uses the customer's active approved version only; test mode may pick any version that is
    not retired (default: the newest)."""
    c = con.execute("SELECT * FROM customers WHERE code = ?", (customer_code,)).fetchone()
    if c is None:
        raise NotFound(f"customer {customer_code!r}")
    if not test_mode:
        if profile_id is not None:
            raise Conflict("production uploads always use the active approved profile; pick a version only in "
                           "test mode")
        if c["active_profile_id"] is None:
            raise Conflict(f"customer {customer_code} has no approved profile; upload in test mode or approve one")
        return con.execute("SELECT * FROM customer_profiles WHERE id = ?", (c["active_profile_id"],)).fetchone()
    if profile_id is None:
        return latest_profile(con, customer_code)
    r = con.execute("SELECT * FROM customer_profiles WHERE id = ? AND customer_id = ?",
                    (profile_id, c["id"])).fetchone()
    if r is None:
        raise NotFound(f"profile {profile_id} of customer {customer_code}")
    if r["status"] == "retired":
        raise Conflict(f"profile {profile_id} is retired")
    return r


def create_document(con: sqlite3.Connection, settings: Settings, *, sha256: str, name: str, content_type: str,
                    size: int, storage_path: str, customer_code: str, test_mode: bool,
                    profile_id: int | None = None) -> int:
    prof = profile_for_upload(con, customer_code, test_mode, profile_id)
    ts = now()
    with tx(con, immediate=True):
        doc_id = con.execute(
            "INSERT INTO documents (sha256, original_name, content_type, size_bytes, storage_path, customer_id, "
            "profile_id, test_mode, status, uploaded_by, uploaded_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (sha256, name, content_type, size, storage_path, prof["customer_id"], prof["id"], int(test_mode),
             "uploaded", actor(), ts, ts)).lastrowid
        audit(con, "document.upload", "document", doc_id, sha256=sha256, size=size, customer=customer_code,
              profile_version=prof["version"], test_mode=test_mode)
        enqueue(con, settings, doc_id, in_tx=True)
    return doc_id


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def enqueue(con: sqlite3.Connection, settings: Settings, document_id: int, *, in_tx: bool = False) -> int:
    def go() -> int:
        doc = con.execute("SELECT status FROM documents WHERE id = ?", (document_id,)).fetchone()
        if doc is None:
            raise NotFound(f"document {document_id}")
        if doc["status"] in DOC_STATUSES_ACTIVE:
            raise Conflict(f"document {document_id} is already {doc['status']}")
        if doc["status"] in ("approved", "rejected"):
            raise Conflict(f"document {document_id} is {doc['status']}; it cannot be reprocessed")
        tid = con.execute("INSERT INTO processing_tasks (document_id, kind, status, max_attempts, created_at) "
                          "VALUES (?, 'extract', 'queued', ?, ?)",
                          (document_id, settings.task_max_attempts, now())).lastrowid
        con.execute("UPDATE documents SET status = 'queued', error = NULL, updated_at = ? WHERE id = ?",
                    (now(), document_id))
        return tid

    if in_tx:
        return go()
    with tx(con, immediate=True):
        tid = go()
        audit(con, "document.process", "document", document_id, task_id=tid)
        return tid


def claim_task(con: sqlite3.Connection, pid: int) -> sqlite3.Row | None:
    """Atomically take the oldest queued task (one worker, one task at a time)."""
    with tx(con, immediate=True):
        row = con.execute(
            "UPDATE processing_tasks SET status = 'running', started_at = ?, worker_pid = ?, attempts = attempts + 1 "
            "WHERE id = (SELECT id FROM processing_tasks WHERE status = 'queued' ORDER BY id LIMIT 1) "
            "RETURNING id, document_id, attempts", (now(), pid)).fetchone()
        if row is not None:
            con.execute("UPDATE documents SET status = 'processing', updated_at = ? WHERE id = ?",
                        (now(), row["document_id"]))
    return row


def finish_task(con: sqlite3.Connection, task_id: int, status: str, error: str | None = None,
                doc_status: str | None = None) -> None:
    """Close a task. ``doc_status`` defaults to failed/cancelled to match the task outcome."""
    with tx(con, immediate=True):
        t = con.execute("SELECT document_id FROM processing_tasks WHERE id = ?", (task_id,)).fetchone()
        con.execute("UPDATE processing_tasks SET status = ?, finished_at = ?, error = ? WHERE id = ?",
                    (status, now(), error, task_id))
        ds = doc_status or {"failed": "failed", "cancelled": "cancelled"}.get(status)
        if ds:
            con.execute("UPDATE documents SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                        (ds, error, now(), t["document_id"]))


def recover_running(con: sqlite3.Connection) -> list[int]:
    """Tasks left 'running' (server or worker died): re-queue if attempts remain, else fail."""
    out = []
    for t in con.execute("SELECT id, document_id, attempts, max_attempts FROM processing_tasks "
                         "WHERE status = 'running'").fetchall():
        if t["attempts"] < t["max_attempts"]:
            with tx(con, immediate=True):
                con.execute("UPDATE processing_tasks SET status = 'queued', worker_pid = NULL WHERE id = ?",
                            (t["id"],))
                con.execute("UPDATE documents SET status = 'queued', updated_at = ? WHERE id = ?",
                            (now(), t["document_id"]))
        else:
            finish_task(con, t["id"], "failed", "worker stopped while processing (attempts exhausted)")
        out.append(t["id"])
    return out


def request_cancel(con: sqlite3.Connection, task_id: int) -> str:
    """Queued → cancelled at once. Running → flagged; the supervisor stops the worker."""
    with tx(con, immediate=True):
        t = con.execute("SELECT status, document_id FROM processing_tasks WHERE id = ?", (task_id,)).fetchone()
        if t is None:
            raise NotFound(f"task {task_id}")
        if t["status"] == "queued":
            con.execute("UPDATE processing_tasks SET status = 'cancelled', finished_at = ? WHERE id = ?",
                        (now(), task_id))
            con.execute("UPDATE documents SET status = 'cancelled', updated_at = ? WHERE id = ?",
                        (now(), t["document_id"]))
            audit(con, "task.cancel", "task", task_id)
            return "cancelled"
        if t["status"] == "running":
            con.execute("UPDATE processing_tasks SET cancel_requested = 1 WHERE id = ?", (task_id,))
            audit(con, "task.cancel_requested", "task", task_id)
            return "cancel_requested"
        raise Conflict(f"task {task_id} is {t['status']}")


# ---------------------------------------------------------------------------
# Extraction results
# ---------------------------------------------------------------------------


def _j(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def save_extraction(con: sqlite3.Connection, *, task_id: int | None, document_id: int, profile_id: int, order,
                    parsed, test_mode: bool, seconds: float, core_version: str, master_version_id: int | None = None,
                    override_ids: list[int] | None = None, raw=None, reconciliation: list | None = None,
                    kind: str = "process", parent_id: int | None = None, root_id: int | None = None,
                    in_tx: bool = False) -> int:
    """Write one immutable extraction (header, pages, lines, issues) and point the document at it.

    ``kind='process'``: from the worker (``parsed`` = the parsed document, ``raw`` = the raw extraction).
    ``kind='review'``: rebuilt with corrections; ``parsed`` is None and page metadata is copied from the parent."""
    o = order.model_dump(mode="json")
    blocking = sum(1 for i in order.issues if i.blocking)

    def go() -> int:
        parser = parsed.parser if parsed is not None else con.execute(
            "SELECT parser FROM extractions WHERE id = ?", (parent_id,)).fetchone()[0]
        eid = con.execute(
            "INSERT INTO extractions (document_id, task_id, profile_id, created_at, core_version, parser, test_mode, "
            "seconds, line_count, issue_count, blocking_count, header_json, product_groups_json, comments_json, "
            "master_version_id, override_ids_json, kind, parent_extraction_id, root_extraction_id, raw_json, "
            "reconciliation_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (document_id, task_id, profile_id, now(), core_version, parser, int(test_mode), round(seconds, 3),
             len(order.lines), len(order.issues), blocking, _j(o["header"]), _j(o["product_groups"]),
             _j(o["comments"]), master_version_id, _j(override_ids or []), kind, parent_id, root_id,
             None if raw is None else raw.model_dump_json(),
             _j([r.model_dump(mode="json") for r in reconciliation or []]))).lastrowid
        if kind == "process" and root_id is None:
            con.execute("UPDATE extractions SET root_extraction_id = id WHERE id = ?", (eid,))
        if parsed is not None:
            for p in parsed.pages:
                con.execute(
                    "INSERT INTO document_pages (extraction_id, page_no, width, height, rotation, word_count, "
                    "text_layer, text_layer_reasons_json, ocr_words, deskew_degrees) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (eid, p.number, p.width, p.height, p.rotation, len(p.words), str(p.text_layer),
                     _j(p.text_layer_reasons), sum(1 for w in p.words if w.source == "ocr"), p.deskew_degrees))
        else:
            con.execute(
                "INSERT INTO document_pages (extraction_id, page_no, width, height, rotation, word_count, text_layer, "
                "text_layer_reasons_json, ocr_words, deskew_degrees) SELECT ?, page_no, width, height, rotation, "
                "word_count, text_layer, text_layer_reasons_json, ocr_words, deskew_degrees FROM document_pages "
                "WHERE extraction_id = ?", (eid, parent_id))
        for ln, lj in zip(order.lines, o["lines"], strict=True):
            con.execute(
                "INSERT INTO order_lines (extraction_id, line_no, line_key, source_row, product_group_id, sku_key, "
                "product_code, colour, size, ordered_quantity, ordered_uom, base_quantity, base_uom, cells_json, "
                "conversion_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, ln.line_no, ln.key, ln.source_row, ln.product_group_id, ln.sku_key, _s(ln.value("productCode")),
                 _s(ln.value("colour")), _s(ln.value("size")), _s(ln.ordered_quantity), ln.ordered_uom,
                 _s(ln.base_quantity), ln.base_uom, _j(lj["cells"]),
                 None if lj["base_conversion"] is None else _j(lj["base_conversion"])))
        for seq, (i, ij) in enumerate(zip(order.issues, o["issues"], strict=True), 1):
            con.execute(
                "INSERT INTO validation_issues (extraction_id, seq, code, severity, blocking, message, field, line_no, "
                "evidence_json, recommended_action) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (eid, seq, str(i.code), str(i.severity), int(i.blocking), i.message, i.field, i.line_no,
                 _j(ij["evidence"]), i.recommended_action))
        status = "exception" if blocking else "pending_review"
        con.execute("UPDATE documents SET current_extraction_id = ?, status = ?, error = NULL, updated_at = ? "
                    "WHERE id = ?", (eid, status, now(), document_id))
        if task_id is not None:
            con.execute("UPDATE processing_tasks SET status = 'done', finished_at = ? WHERE id = ?", (now(), task_id))
        audit(con, "document.extracted" if kind == "process" else "document.revised", "document", document_id,
              extraction_id=eid, lines=len(order.lines), blocking=blocking, task_id=task_id, parent=parent_id)
        return eid

    if in_tx:
        return go()
    with tx(con, immediate=True):
        return go()


def _s(v: Any) -> str | None:
    return None if v is None else str(v)


def existing_hashes(con: sqlite3.Connection, document_id: int, sha256: str) -> frozenset[str]:
    """Hash of this document if another (non-cancelled) document has the same content: feeds DUPLICATE_DOCUMENT."""
    row = con.execute("SELECT 1 FROM documents WHERE sha256 = ? AND id <> ? AND status <> 'cancelled' LIMIT 1",
                      (sha256, document_id)).fetchone()
    return frozenset({sha256}) if row else frozenset()


def existing_po_numbers(con: sqlite3.Connection, document_id: int, customer_id: int) -> frozenset[str]:
    """PO numbers already extracted for the same customer from *other* documents (DUPLICATE_PO_NUMBER)."""
    rows = con.execute(
        "SELECT json_extract(e.header_json, '$.cells.poNumber.value') AS po FROM documents d "
        "JOIN extractions e ON e.id = d.current_extraction_id "
        "WHERE d.customer_id = ? AND d.id <> ? AND d.status NOT IN ('cancelled', 'rejected')",
        (customer_id, document_id)).fetchall()
    return frozenset(r["po"] for r in rows if r["po"])
