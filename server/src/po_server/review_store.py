"""Review: corrections, revisions, approval and rejection (§16, §17.1, §12.6).

A batch of corrections produces one new immutable extraction (``kind='review'``), rebuilt from the root extraction's
raw output plus *all* corrections made on that root, with the same profile version and master data (version and
override ids) as the root. Reprocessing the document starts a new root; earlier corrections stay in the history.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from po_server.db import now, tx
from po_server.settings import Settings
from po_server.store import Conflict, NotFound, _j, actor, audit, existing_hashes, existing_po_numbers

EDITABLE_STATUSES = ("pending_review", "exception")
NEVER_OVERRIDE = frozenset({"PROFILE_NOT_APPROVED"})
MAX_CHANGES = 500


@dataclass
class Change:
    op: str  # setHeader | setLine | addLine | deleteLine | ackIssue (field = issue code)
    line: str | None = None
    field: str | None = None
    value: str | None = None
    after: str | None = None
    cells: dict[str, str | None] | None = None
    # LLM proposals (§10.2): where the evidence check found the text; for addLine, per cell
    provenance: dict[str, Any] | None = None
    cell_provenance: dict[str, dict[str, Any]] | None = None


@dataclass
class LlmApply:
    """An LLM proposal being applied: every change of the batch is recorded as LLM-sourced."""

    job_id: int
    disagreements: list[str]
    header: bool
    lines: bool


def _prov(p: dict[str, Any] | None) -> str | None:
    if p is None:
        return None
    from po_core.models import Provenance

    return Provenance.model_validate(p).model_dump_json(exclude_none=True)


def _doc(con: sqlite3.Connection, doc_id: int) -> sqlite3.Row:
    d = con.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if d is None:
        raise NotFound(f"document {doc_id}")
    return d


def _check_current(d: sqlite3.Row, revision: int) -> None:
    if d["status"] not in EDITABLE_STATUSES:
        raise Conflict(f"document {d['id']} is {d['status']}; only documents waiting for review can change")
    if d["current_extraction_id"] != revision:
        raise Conflict(f"revision {revision} is not the current one ({d['current_extraction_id']}); reload")


def _fold(rows: list, applied: list | None = None):
    """Corrections rows (in id order) -> po_core Corrections. Later edits of the same cell win.
    ``applied``: llm_applications rows of the same root (their disagreements become LLM_RECONCILIATION issues)."""
    from po_core.models import EditInfo, Provenance
    from po_core.review import AddedLine, CellEdit, Corrections, LlmApplied

    c = Corrections()
    for r in rows:
        src = r["source"] or "reviewer"
        e = EditInfo(original_raw=None, editor=r["actor"], edited_at=datetime.fromisoformat(r["at"]),
                     reason=r["reason"], source=src, llm_job_id=r["llm_job_id"] if src == "llm" else None)
        prov = Provenance.model_validate_json(r["provenance_json"]) if r["provenance_json"] else None
        match r["op"]:
            case "setHeader":
                c.header[r["field"]] = CellEdit(raw=r["new_raw"], edit=e, provenance=prov)
            case "setLine":
                c.lines.setdefault(r["line_key"], {})[r["field"]] = CellEdit(raw=r["new_raw"], edit=e,
                                                                             provenance=prov)
            case "addLine":
                c.added.append(AddedLine(key=r["line_key"], after=r["after_key"], edit=e))
            case "deleteLine":
                c.deleted[r["line_key"]] = e
            case "ackIssue":
                c.acknowledged[r["field"]] = e
    for a in applied or []:
        e = EditInfo(original_raw=None, editor=a["actor"], edited_at=datetime.fromisoformat(a["at"]),
                     reason=a["reason"], source="llm", llm_job_id=a["job_id"])
        c.llm.append(LlmApplied(job_id=a["job_id"], disagreements=json.loads(a["disagreements_json"]), edit=e))
    return c


def _context(con: sqlite3.Connection, settings: Settings, d: sqlite3.Row, root: sqlite3.Row):
    """Profile (status from the DB, §8.1) and the master data the root extraction used."""
    from po_core.profiles.loader import validate_profile_data

    from po_server import master_store
    from po_server.worker import load_master

    prof_row = con.execute("SELECT * FROM customer_profiles WHERE id = ?", (root["profile_id"],)).fetchone()
    profile = validate_profile_data({**json.loads(prof_row["profile_json"]), "status": prof_row["status"]})
    vid = root["master_version_id"]
    if vid is not None:
        master = master_store.build(con, vid, override_ids=json.loads(root["override_ids_json"] or "[]"))
    else:
        master = load_master(settings)
    return profile, master


def apply_corrections(con: sqlite3.Connection, settings: Settings, doc_id: int, revision: int,
                      changes: list[Change], reason: str | None, llm: LlmApply | None = None) -> int:
    """Validate and record a batch of changes, rebuild the order, store it as a new revision. Returns its id."""
    import po_core
    from po_core.models import RawOrder
    from po_core.pipeline import rebuild
    from po_core.review import ACKNOWLEDGEABLE, EDITABLE_LINE_FIELDS, MAX_INPUT, reconcile

    if not changes:
        raise Conflict("no changes")
    if len(changes) > MAX_CHANGES:
        raise Conflict(f"at most {MAX_CHANGES} changes per request")
    t0 = time.perf_counter()
    with tx(con, immediate=True):
        d = _doc(con, doc_id)
        _check_current(d, revision)
        cur = con.execute("SELECT * FROM extractions WHERE id = ?", (revision,)).fetchone()
        root = con.execute("SELECT * FROM extractions WHERE id = ?", (cur["root_extraction_id"],)).fetchone() \
            if cur["root_extraction_id"] else None
        if root is None or root["raw_json"] is None:
            raise Conflict("this extraction was made before corrections were supported; reprocess the document")
        profile, master = _context(con, settings, d, root)
        lines = {r["line_key"]: r for r in con.execute(
            "SELECT line_key, cells_json FROM order_lines WHERE extraction_id = ?", (revision,))}
        header = json.loads(cur["header_json"])["cells"]
        header_keys = {*profile.header.keys(), *profile.extra_fields.keys()}
        prev = con.execute("SELECT * FROM corrections WHERE root_extraction_id = ? ORDER BY id",
                           (root["id"],)).fetchall()
        prev_applied = con.execute("SELECT * FROM llm_applications WHERE root_extraction_id = ? ORDER BY id",
                                   (root["id"],)).fetchall()
        n_added = sum(1 for r in prev if r["op"] == "addLine")
        src, job = ("llm", llm.job_id) if llm else ("reviewer", None)
        last_added: str | None = None
        ts, who = now(), actor()
        rows: list[tuple] = []

        def text(v: str | None) -> str | None:
            if v is not None and len(v) > MAX_INPUT:
                raise Conflict(f"a value is longer than {MAX_INPUT} characters")
            return v

        for ch in changes:
            if ch.op == "setHeader":
                if ch.field not in header_keys:
                    raise Conflict(f"'{ch.field}' is not a header field of this profile")
                old = header.get(ch.field) or {}
                rows.append(("setHeader", None, ch.field, None, old.get("raw"), _j(old.get("value")),
                             text(ch.value), src, job, _prov(ch.provenance)))
            elif ch.op == "setLine":
                if ch.line not in lines:
                    raise Conflict(f"line {ch.line} is not in revision {revision}")
                if ch.field not in EDITABLE_LINE_FIELDS:
                    raise Conflict(f"'{ch.field}' cannot be edited" + (
                        " (converted and derived values recompute from the ordered quantity, UOM and master data)"
                        if ch.field in ("baseQuantity", "skuKey", "baseUom") else ""))
                old = json.loads(lines[ch.line]["cells_json"]).get(ch.field) or {}
                rows.append(("setLine", ch.line, ch.field, None, old.get("raw"), _j(old.get("value")),
                             text(ch.value), src, job, _prov(ch.provenance)))
            elif ch.op == "addLine":
                after = last_added if ch.after == "@prev" else ch.after  # "@prev": after the line added before
                if after is not None and after not in lines:
                    raise Conflict(f"line {after} is not in revision {revision}")
                n_added += 1
                key = last_added = f"a{n_added}"
                rows.append(("addLine", key, None, after, None, None, None, src, job, None))
                for f, v in (ch.cells or {}).items():
                    if f not in EDITABLE_LINE_FIELDS:
                        raise Conflict(f"'{f}' cannot be edited")
                    rows.append(("setLine", key, f, None, None, None, text(v), src, job,
                                 _prov((ch.cell_provenance or {}).get(f))))
                lines[key] = {"line_key": key, "cells_json": "{}"}  # later changes in the batch may refer to it
            elif ch.op == "ackIssue":
                if ch.field not in ACKNOWLEDGEABLE:
                    raise Conflict(f"'{ch.field}' cannot be acknowledged; correct the data, or approve with an "
                                   "override (§16.6)")
                if not con.execute("SELECT 1 FROM validation_issues WHERE extraction_id = ? AND code = ?",
                                   (revision, ch.field)).fetchone():
                    raise Conflict(f"revision {revision} has no {ch.field} issue")
                if not (reason or "").strip():
                    raise Conflict("acknowledging an issue needs a reason (what you checked on the document)")
                rows.append(("ackIssue", None, ch.field, None, None, None, None, src, job, None))
            elif ch.op == "deleteLine":
                if ch.line not in lines:
                    raise Conflict(f"line {ch.line} is not in revision {revision}")
                rows.append(("deleteLine", ch.line, None, None, None, None, None, src, job, None))
            else:
                raise Conflict(f"unknown change {ch.op!r}")

        # fold everything (earlier rows + this batch) and rebuild
        cols = ("op", "line_key", "field", "after_key", "old_raw", "old_value_json", "new_raw", "source",
                "llm_job_id", "provenance_json")
        fake = [dict(zip(cols, r, strict=True)) | {"actor": who, "at": ts, "reason": reason} for r in rows]
        new_app = [{"job_id": llm.job_id, "disagreements_json": _j(llm.disagreements), "actor": who, "at": ts,
                    "reason": reason}] if llm else []
        corrections = _fold([*prev, *fake], [*prev_applied, *new_app])
        raw = RawOrder.model_validate_json(root["raw_json"])
        order = rebuild(raw, profile, master, corrections, test_mode=bool(d["test_mode"]),
                        existing_po_numbers=existing_po_numbers(con, doc_id, d["customer_id"]),
                        existing_hashes=existing_hashes(con, doc_id, d["sha256"]))
        order = order.model_copy(update={"document_hash": d["sha256"]})
        from po_server.store import save_extraction

        eid = save_extraction(
            con, task_id=None, document_id=doc_id, profile_id=root["profile_id"], order=order, parsed=None,
            test_mode=bool(d["test_mode"]), seconds=time.perf_counter() - t0, core_version=po_core.__version__,
            master_version_id=root["master_version_id"], override_ids=json.loads(root["override_ids_json"] or "[]"),
            reconciliation=reconcile(order, profile, has_master=master is not None), kind="review",
            parent_id=revision, root_id=root["id"],
            in_tx=True)
        con.executemany(
            "INSERT INTO corrections (document_id, root_extraction_id, made_on_extraction_id, result_extraction_id, "
            "op, line_key, field, after_key, old_raw, old_value_json, new_raw, source, llm_job_id, provenance_json, "
            "reason, actor, at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(doc_id, root["id"], revision, eid, *r, reason, who, ts) for r in rows])
        if llm:
            con.execute(
                "INSERT INTO llm_applications (job_id, document_id, root_extraction_id, made_on_extraction_id, "
                "result_extraction_id, applied_header, applied_lines, disagreements_json, reason, actor, at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (llm.job_id, doc_id, root["id"], revision, eid, int(llm.header), int(llm.lines),
                 _j(llm.disagreements), reason, who, ts))
        audit(con, "document.corrected", "document", doc_id, revision=eid, parent=revision, changes=len(rows),
              reason=reason)
    return eid


# ---------------------------------------------------------------------------
# Approval and rejection (§16.6, §12.6)
# ---------------------------------------------------------------------------


def snapshot(con: sqlite3.Connection, extraction: sqlite3.Row) -> dict[str, Any]:
    """§12.6: what the approved quantities were converted with. Later master-data changes never alter it."""
    prof = con.execute("SELECT id, version, sha256 FROM customer_profiles WHERE id = ?",
                       (extraction["profile_id"],)).fetchone()
    mv = None
    if extraction["master_version_id"] is not None:
        r = con.execute("SELECT id, sha256, source_name FROM master_versions WHERE id = ?",
                        (extraction["master_version_id"],)).fetchone()
        mv = {"id": r["id"], "sha256": r["sha256"], "source": r["source_name"]}
    ids = json.loads(extraction["override_ids_json"] or "[]")
    overrides = [dict(r) for r in con.execute(
        f"SELECT id, customer_id, item, from_uom, to_uom, factor, level_version, effective_from, effective_to "
        f"FROM customer_pack_overrides WHERE id IN ({','.join('?' * len(ids))})", ids)] if ids else []
    lines = [{"line_no": r["line_no"], "key": r["line_key"], "sku_key": r["sku_key"],
              "ordered_quantity": r["ordered_quantity"], "ordered_uom": r["ordered_uom"],
              "base_quantity": r["base_quantity"], "base_uom": r["base_uom"],
              "conversion": json.loads(r["conversion_json"]) if r["conversion_json"] else None}
             for r in con.execute("SELECT * FROM order_lines WHERE extraction_id = ? ORDER BY line_no",
                                  (extraction["id"],))]
    return {"extraction_id": extraction["id"], "profile": dict(prof), "master_version": mv,
            "pack_overrides": overrides, "lines": lines}


def approve(con: sqlite3.Connection, settings: Settings, doc_id: int, revision: int, reason: str | None) -> int:
    reason = (reason or "").strip() or None
    with tx(con, immediate=True):
        d = _doc(con, doc_id)
        _check_current(d, revision)
        if d["test_mode"]:
            raise Conflict("test-mode results cannot be approved; upload the document again without test mode")
        e = con.execute("SELECT * FROM extractions WHERE id = ?", (revision,)).fetchone()
        prof = con.execute("SELECT approved_at FROM customer_profiles WHERE id = ?", (e["profile_id"],)).fetchone()
        if prof["approved_at"] is None:
            raise Conflict("the profile version used was never approved")
        blocking = con.execute("SELECT seq, code, message, line_no, field FROM validation_issues "
                               "WHERE extraction_id = ? AND blocking = 1 ORDER BY seq", (revision,)).fetchall()
        if blocking:
            codes = sorted({b["code"] for b in blocking})
            if NEVER_OVERRIDE & set(codes):
                raise Conflict(f"cannot be approved: {', '.join(sorted(NEVER_OVERRIDE & set(codes)))}")
            if not settings.allow_blocking_override:
                raise Conflict(f"{len(blocking)} blocking issue(s) are open ({', '.join(codes)}); correct them "
                               "first (overriding is switched off: PO_ALLOW_BLOCKING_OVERRIDE)")
            if reason is None:
                raise Conflict(f"{len(blocking)} blocking issue(s) are open; overriding them needs a reason")
        did = con.execute(
            "INSERT INTO decisions (document_id, extraction_id, decision, actor, at, reason, overridden_issues_json, "
            "snapshot_json) VALUES (?,?,?,?,?,?,?,?)",
            (doc_id, revision, "approved", actor(), now(), reason, _j([dict(b) for b in blocking]),
             _j(snapshot(con, e)))).lastrowid
        con.execute("UPDATE documents SET status = 'approved', decision_id = ?, updated_at = ? WHERE id = ?",
                    (did, now(), doc_id))
        from po_server.learning_store import suggest_from_approval

        suggest_from_approval(con, doc_id, revision)  # §17: confirmed corrections -> suggestions (not applied)
        audit(con, "document.approve", "document", doc_id, extraction_id=revision, decision_id=did,
              overridden=[b["code"] for b in blocking], reason=reason)
    return did


def reject(con: sqlite3.Connection, doc_id: int, revision: int, reason: str | None) -> int:
    reason = (reason or "").strip()
    if not reason:
        raise Conflict("a rejection needs a reason")
    with tx(con, immediate=True):
        d = _doc(con, doc_id)
        _check_current(d, revision)
        did = con.execute(
            "INSERT INTO decisions (document_id, extraction_id, decision, actor, at, reason, overridden_issues_json) "
            "VALUES (?,?,?,?,?,?,?)", (doc_id, revision, "rejected", actor(), now(), reason, "[]")).lastrowid
        con.execute("UPDATE documents SET status = 'rejected', decision_id = ?, updated_at = ? WHERE id = ?",
                    (did, now(), doc_id))
        audit(con, "document.reject", "document", doc_id, extraction_id=revision, decision_id=did, reason=reason)
    return did

