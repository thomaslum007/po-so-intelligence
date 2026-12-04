"""Local LLM jobs (§10.2, §8.4, §15; ADR-011). Off unless ``PO_LLM_ENGINE=ollama``.

The API process only records requests; the worker runs the model (one job at a time, after document tasks). The
model never changes an order or a profile by itself:
- fallback: a checked proposal is stored; a reviewer applies it (``apply_proposal``) as LLM-sourced corrections;
- explain: text for the reviewer, labelled as LLM output;
- bootstrap: a *draft* profile version, which goes through testing, regression and approval like any other.
Jobs store ids and page numbers as input, never document text; logs carry ids and timings only (§20).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from po_server.db import now, tx
from po_server.settings import Settings
from po_server.store import Conflict, NotFound, _j, actor, audit

log = logging.getLogger("po_server.llm")
MAX_SAMPLES = 5


def _off(settings: Settings) -> None:
    if settings.llm_engine == "none":
        raise Conflict("the local LLM is off (set PO_LLM_ENGINE=ollama to use it; see ADR-011)")


def get_job(con: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    r = con.execute("SELECT j.*, c.code AS customer_code FROM llm_jobs j JOIN customers c ON c.id = j.customer_id "
                    "WHERE j.id = ?", (job_id,)).fetchone()
    if r is None:
        raise NotFound(f"LLM job {job_id}")
    return r


def _insert(con: sqlite3.Connection, kind: str, customer_id: int, inp: dict[str, Any], *,
            document_id: int | None = None, extraction_id: int | None = None) -> int:
    jid = con.execute(
        "INSERT INTO llm_jobs (kind, customer_id, document_id, extraction_id, input_json, status, requested_by, "
        "requested_at) VALUES (?,?,?,?,?,?,?,?)",
        (kind, customer_id, document_id, extraction_id, _j(inp), "queued", actor(), now())).lastrowid
    audit(con, f"llm.{kind}.request", "llm_job", jid, document_id=document_id, **inp)
    return jid


def _current(con: sqlite3.Connection, doc_id: int, revision: int) -> sqlite3.Row:
    d = con.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if d is None:
        raise NotFound(f"document {doc_id}")
    if d["current_extraction_id"] != revision:
        raise Conflict(f"revision {revision} is not the current one ({d['current_extraction_id']}); reload")
    return d


def request_fallback(con: sqlite3.Connection, settings: Settings, doc_id: int, revision: int, page: int) -> int:
    _off(settings)
    with tx(con, immediate=True):
        d = _current(con, doc_id, revision)
        if d["status"] not in ("pending_review", "exception"):
            raise Conflict(f"document {doc_id} is {d['status']}; proposals are for documents waiting for review")
        pages = con.execute("SELECT COUNT(*) FROM document_pages WHERE extraction_id = ?", (revision,)).fetchone()[0]
        if pages and not 1 <= page <= pages:
            raise Conflict(f"the document has {pages} page(s)")
        return _insert(con, "fallback", d["customer_id"], {"page": page}, document_id=doc_id, extraction_id=revision)


def request_explain(con: sqlite3.Connection, settings: Settings, doc_id: int, revision: int, seq: int) -> int:
    _off(settings)
    with tx(con, immediate=True):
        d = _current(con, doc_id, revision)
        if not con.execute("SELECT 1 FROM validation_issues WHERE extraction_id = ? AND seq = ?",
                           (revision, seq)).fetchone():
            raise NotFound(f"issue {seq} of revision {revision}")
        return _insert(con, "explain", d["customer_id"], {"seq": seq}, document_id=doc_id, extraction_id=revision)


def request_bootstrap(con: sqlite3.Connection, settings: Settings, customer_code: str, sample_ids: list[int]) -> int:
    _off(settings)
    from po_core.llm.bootstrap import MAX_SAMPLES as HI
    from po_core.llm.bootstrap import MIN_SAMPLES as LO

    ids = sorted(set(sample_ids))
    if not LO <= len(ids) <= HI:
        raise Conflict(f"choose {LO}–{HI} samples")
    with tx(con, immediate=True):
        c = _customer(con, customer_code)
        found = {r[0] for r in con.execute(
            f"SELECT id FROM bootstrap_samples WHERE customer_id = ? AND id IN ({','.join('?' * len(ids))})",
            (c["id"], *ids))}
        if found != set(ids):
            raise NotFound(f"samples {sorted(set(ids) - found)} of {customer_code}")
        return _insert(con, "bootstrap", c["id"], {"samples": ids})


def _customer(con: sqlite3.Connection, code: str) -> sqlite3.Row:
    c = con.execute("SELECT * FROM customers WHERE code = ?", (code,)).fetchone()
    if c is None:
        raise NotFound(f"customer {code!r}")
    return c


def add_sample(con: sqlite3.Connection, settings: Settings, customer_code: str, tmp: Path, name: str) -> int:
    """Store an inspected PDF as a bootstrap sample (same content-addressed storage as documents)."""
    from po_core.documents import inspect_file

    from po_server.store import store_original

    info = inspect_file(tmp, max_bytes=settings.max_upload_bytes)
    if info.content_type != "application/pdf":
        raise Conflict("bootstrap samples must be PDFs with a text layer")
    with tx(con, immediate=True):
        c = _customer(con, customer_code)
        if con.execute("SELECT COUNT(*) FROM bootstrap_samples WHERE customer_id = ?", (c["id"],)).fetchone()[0] \
                >= 20:
            raise Conflict("at most 20 samples per customer")
        old = con.execute("SELECT id FROM bootstrap_samples WHERE customer_id = ? AND sha256 = ?",
                          (c["id"], info.sha256)).fetchone()
        if old:
            return old["id"]
        rel = store_original(settings, tmp, info.sha256, info.content_type)
        sid = con.execute(
            "INSERT INTO bootstrap_samples (customer_id, sha256, original_name, storage_path, size_bytes, "
            "uploaded_by, uploaded_at) VALUES (?,?,?,?,?,?,?)",
            (c["id"], info.sha256, name, rel, info.size, actor(), now())).lastrowid
        audit(con, "bootstrap.sample.add", "customer", c["id"], sample_id=sid, sha256=info.sha256)
    return sid


# ---------------------------------------------------------------------------
# Worker side
# ---------------------------------------------------------------------------


def claim_job(con: sqlite3.Connection, pid: int) -> sqlite3.Row | None:
    with tx(con, immediate=True):
        r = con.execute("SELECT id FROM llm_jobs WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
        if r is None:
            return None
        con.execute("UPDATE llm_jobs SET status = 'running', started_at = ?, worker_pid = ? WHERE id = ?",
                    (now(), pid, r["id"]))
    return get_job(con, r["id"])


def recover_jobs(con: sqlite3.Connection) -> int:
    """Jobs left running by a worker that stopped are queued again (they only store a result)."""
    with tx(con, immediate=True):
        return con.execute("UPDATE llm_jobs SET status = 'queued', started_at = NULL, worker_pid = NULL "
                           "WHERE status = 'running'").rowcount


def _finish(con: sqlite3.Connection, job_id: int, status: str, *, model: str | None, seconds: float,
            output: Any = None, error: str | None = None, profile_id: int | None = None) -> None:
    with tx(con, immediate=True):
        con.execute("UPDATE llm_jobs SET status = ?, finished_at = ?, model = ?, seconds = ?, output_json = ?, "
                    "error = ?, result_profile_id = ? WHERE id = ?",
                    (status, now(), model, round(seconds, 1), None if output is None else _j(output), error,
                     profile_id, job_id))
        audit(con, f"llm.job.{status}", "llm_job", job_id, seconds=round(seconds, 1), model=model,
              result_profile_id=profile_id, error=error)


def _profile_of(con: sqlite3.Connection, extraction: sqlite3.Row):
    from po_core.profiles.loader import validate_profile_data

    p = con.execute("SELECT * FROM customer_profiles WHERE id = ?", (extraction["profile_id"],)).fetchone()
    return validate_profile_data({**json.loads(p["profile_json"]), "status": p["status"]})


def execute_job(con: sqlite3.Connection, settings: Settings, job: sqlite3.Row, client, parser) -> None:
    t0 = time.perf_counter()
    model = getattr(client, "model", None)
    try:
        if client is None:
            raise RuntimeError("the local LLM is off (PO_LLM_ENGINE=none)")
        inp = json.loads(job["input_json"])
        profile_id = None
        if job["kind"] == "fallback":
            out = _fallback(con, settings, job, inp, client, parser)
        elif job["kind"] == "explain":
            out = _explain(con, job, inp, client)
        else:
            out, profile_id = _bootstrap(con, settings, job, inp, client, parser)
        _finish(con, job["id"], "done", model=model, seconds=time.perf_counter() - t0, output=out,
                profile_id=profile_id)
        log.info("LLM job %s (%s) done in %.1f s", job["id"], job["kind"], time.perf_counter() - t0)
    except Exception as e:
        # error text only, never document content (§20)
        log.warning("LLM job %s (%s) failed: %s", job["id"], job["kind"], type(e).__name__)
        _finish(con, job["id"], "failed", model=model, seconds=time.perf_counter() - t0,
                error=f"{type(e).__name__}: {e}"[:500])


def _fallback(con, settings, job, inp, client, parser) -> dict[str, Any]:
    from po_core.llm.fallback import propose
    from po_core.models import RawOrder
    from po_core.pipeline import rebuild

    ext = con.execute("SELECT * FROM extractions WHERE id = ?", (job["extraction_id"],)).fetchone()
    root = con.execute("SELECT * FROM extractions WHERE id = ?", (ext["root_extraction_id"] or ext["id"],)).fetchone()
    doc = con.execute("SELECT * FROM documents WHERE id = ?", (job["document_id"],)).fetchone()
    profile = _profile_of(con, root)
    parsed = parser.parse(settings.data_dir / doc["storage_path"])
    # the deterministic reading (no corrections) gives the signals the proposal is reconciled with
    det = rebuild(RawOrder.model_validate_json(root["raw_json"]), profile, None, test_mode=True) \
        if root["raw_json"] else None
    return propose(client, parsed, int(inp["page"]), profile, det).model_dump(mode="json")


def _explain(con, job, inp, client) -> dict[str, Any]:
    from po_core.llm.explain import cells_for, explain
    from po_core.models import Cell, ValidationIssue

    eid = job["extraction_id"]
    r = con.execute("SELECT * FROM validation_issues WHERE extraction_id = ? AND seq = ?",
                    (eid, inp["seq"])).fetchone()
    issue = ValidationIssue(code=r["code"], severity=r["severity"], blocking=bool(r["blocking"]),
                            message=r["message"], field=r["field"], line_no=r["line_no"],
                            evidence=json.loads(r["evidence_json"]), recommended_action=r["recommended_action"])
    ext = con.execute("SELECT header_json FROM extractions WHERE id = ?", (eid,)).fetchone()
    header = {k: Cell.model_validate(v) for k, v in json.loads(ext["header_json"])["cells"].items()}
    line = None
    if issue.line_no is not None:
        lr = con.execute("SELECT cells_json FROM order_lines WHERE extraction_id = ? AND line_no = ?",
                         (eid, issue.line_no)).fetchone()
        line = None if lr is None else {k: Cell.model_validate(v) for k, v in json.loads(lr["cells_json"]).items()}
    return explain(client, issue, cells_for(issue, header, line)).model_dump(mode="json")


def _bootstrap(con, settings, job, inp, client, parser) -> tuple[dict[str, Any], int | None]:
    from po_core.llm.bootstrap import bootstrap

    from po_server import profile_store

    c = con.execute("SELECT * FROM customers WHERE id = ?", (job["customer_id"],)).fetchone()
    rows = con.execute(f"SELECT * FROM bootstrap_samples WHERE id IN ({','.join('?' * len(inp['samples']))}) "
                       "ORDER BY id", inp["samples"]).fetchall()
    docs = [parser.parse(settings.data_dir / r["storage_path"]) for r in rows]
    b = bootstrap(client, docs, c["code"], c["name"] or c["code"])
    out = b.model_dump(mode="json")
    if b.problems:
        return out, None
    pid = profile_store.create_version(con, c["code"], b.profile,
                                       note=f"drafted by LLM job {job['id']} ({client.model}); check every assumption")
    return out, pid


# ---------------------------------------------------------------------------
# Applying a proposal (reviewer action)
# ---------------------------------------------------------------------------


def apply_proposal(con: sqlite3.Connection, settings: Settings, job_id: int, revision: int, *, header: bool,
                   lines: bool, reason: str | None) -> int:
    """Header values become LLM-sourced header corrections; the proposed lines replace the lines read on that page.
    Returns the new revision. Disagreements recorded with the job block approval until acknowledged."""
    from po_server.review_store import Change, LlmApply, apply_corrections

    job = get_job(con, job_id)
    if job["kind"] != "fallback" or job["status"] != "done":
        raise Conflict(f"LLM job {job_id} is not a finished fallback proposal")
    if not (header or lines):
        raise Conflict("choose the header values, the lines, or both")
    if not (reason or "").strip():
        raise Conflict("applying an LLM proposal needs a reason (what you compared it with)")
    prop = json.loads(job["output_json"])
    doc_id = job["document_id"]
    changes: list[Change] = []
    if header:
        changes += [Change(op="setHeader", field=k, value=v["raw"], provenance=_prov(v))
                    for k, v in prop["header"].items() if v is not None]
    if lines and prop["lines"]:
        page = prop["page"]
        rows = con.execute("SELECT line_key, cells_json FROM order_lines WHERE extraction_id = ? ORDER BY line_no",
                           (revision,)).fetchall()
        before: str | None = None
        for r in rows:
            p = _page(json.loads(r["cells_json"]))
            if p == page:
                changes.append(Change(op="deleteLine", line=r["line_key"]))
            elif p is not None and p < page:
                before = r["line_key"]
        for i, ln in enumerate(prop["lines"]):
            cells = {f: v["raw"] for f, v in ln.items() if v is not None}
            changes.append(Change(op="addLine", after=before if i == 0 else "@prev", cells=cells,
                                  cell_provenance={f: _prov(v) for f, v in ln.items() if v is not None}))
    if not changes:
        raise Conflict("the proposal has nothing to apply")
    llm = LlmApply(job_id=job_id, disagreements=list(prop["disagreements"]) if lines or header else [],
                   header=header, lines=lines)
    return apply_corrections(con, settings, doc_id, revision, changes, reason, llm=llm)


def _prov(v: dict[str, Any]) -> dict[str, Any]:
    return {"method": "llm", "page": v.get("page"), "bbox": v.get("bbox")}


def _page(cells: dict[str, Any]) -> int | None:
    for c in cells.values():
        p = (c.get("provenance") or {}).get("page")
        if p:
            return p
    return None
