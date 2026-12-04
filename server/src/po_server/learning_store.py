"""Learning loop and regression (§17, §16.4, §8.1, §23.1, §23.3).

- Regression corpus: stored documents with ground truth, per customer; entries are immutable.
- Regression runs: a profile version (exact content) over the corpus, compared with the active approved version on
  the same documents and master data. Run by the worker.
- Approval gate: approving a profile version needs a finished run of that content on the current corpus with every
  regression explained. A customer without a corpus can still approve (recorded as such).
- Suggestions: from confirmed corrections (at order approval) and from teach-by-clicking. Never applied
  automatically; approving a selection creates one new draft profile version.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from decimal import Decimal
from typing import Any

from po_server.db import now, tx
from po_server.settings import Settings
from po_server.store import Conflict, NotFound, _j, actor, audit

log = logging.getLogger("po_server.learning")


def _customer(con: sqlite3.Connection, code: str) -> sqlite3.Row:
    c = con.execute("SELECT * FROM customers WHERE code = ?", (code,)).fetchone()
    if c is None:
        raise NotFound(f"customer {code!r}")
    return c


def _profile(con: sqlite3.Connection, pid: int) -> sqlite3.Row:
    r = con.execute("SELECT p.*, c.code AS customer_code, c.active_profile_id FROM customer_profiles p "
                    "JOIN customers c ON c.id = p.customer_id WHERE p.id = ?", (pid,)).fetchone()
    if r is None:
        raise NotFound(f"profile {pid}")
    return r


def _load_profile(row: sqlite3.Row):
    from po_core.profiles.loader import validate_profile_data

    return validate_profile_data({**json.loads(row["profile_json"]), "status": row["status"]})


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Corpus (§23.1)
# ---------------------------------------------------------------------------


def _s(v: Any) -> str | None:
    if v is None or v == "":
        return None
    return format(v, "f") if isinstance(v, Decimal) else str(v)


def truth_from_approved(con: sqlite3.Connection, doc: sqlite3.Row) -> dict[str, Any]:
    """Ground truth from an approved order: the values the reviewer checked and approved."""
    dec = con.execute("SELECT * FROM decisions WHERE id = ?", (doc["decision_id"],)).fetchone()
    e = con.execute("SELECT * FROM extractions WHERE id = ?", (dec["extraction_id"],)).fetchone()
    header = json.loads(e["header_json"])
    h = {k: _s(c.get("value")) for k, c in header.get("cells", {}).items()
         if not k.startswith("printed") and _s(c.get("value")) is not None}
    lines = []
    for r in con.execute("SELECT * FROM order_lines WHERE extraction_id = ? ORDER BY line_no", (e["id"],)):
        cells = json.loads(r["cells_json"])
        t = {k: _s((cells.get(k) or {}).get("value")) for k in ("productCode", "colour", "size")}
        t |= {"quantity": r["ordered_quantity"], "uom": r["ordered_uom"]}
        lines.append({k: v for k, v in t.items() if v is not None})
    return {"document": doc["original_name"], "customer": doc["customer_code"], "status": "verified",
            "labelledBy": f"approved order (document {doc['id']}, decision {dec['id']})", "verifiedBy": dec["actor"],
            "notes": "Created from the approved order: the reviewer's approved values.", "header": h,
            "lines": lines}


def add_corpus_entry(con: sqlite3.Connection, customer_code: str, document_id: int,
                     truth: dict[str, Any] | None = None, note: str | None = None) -> int:
    from po_core.scoring import GroundTruth
    from pydantic import ValidationError

    c = _customer(con, customer_code)
    with tx(con, immediate=True):
        d = con.execute("SELECT d.*, c.code AS customer_code FROM documents d JOIN customers c "
                        "ON c.id = d.customer_id WHERE d.id = ?", (document_id,)).fetchone()
        if d is None:
            raise NotFound(f"document {document_id}")
        if d["customer_id"] != c["id"]:
            raise Conflict(f"document {document_id} belongs to {d['customer_code']}, not {customer_code}")
        if con.execute("SELECT 1 FROM regression_corpus WHERE document_id = ? AND status = 'active'",
                       (document_id,)).fetchone():
            raise Conflict(f"document {document_id} is already in the corpus; retire that entry first")
        if truth is None:
            if d["status"] != "approved":
                raise Conflict(f"document {document_id} is {d['status']}: only an approved order can be its own "
                               "ground truth; otherwise give a truth file")
            truth, source = truth_from_approved(con, d), "approvedOrder"
        else:
            source = "truthFile"
        try:
            gt = GroundTruth.model_validate(truth)
        except ValidationError as e:
            raise Conflict(f"invalid ground truth: {e.errors()[0]['loc']} {e.errors()[0]['msg']}") from None
        if gt.customer != customer_code:
            raise Conflict(f"the truth file is for {gt.customer}, not {customer_code}")
        text = gt.model_dump_json(by_alias=True)
        eid = con.execute(
            "INSERT INTO regression_corpus (customer_id, document_id, truth_json, truth_sha256, truth_status, source, "
            "status, note, added_by, added_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (c["id"], document_id, text, _sha(text), gt.status, source, "active", note, actor(), now())).lastrowid
        audit(con, "corpus.add", "regression_corpus", eid, customer=customer_code, document_id=document_id,
              source=source, truth_status=gt.status)
    return eid


def retire_corpus_entry(con: sqlite3.Connection, entry_id: int, note: str | None = None) -> None:
    with tx(con, immediate=True):
        r = con.execute("SELECT * FROM regression_corpus WHERE id = ?", (entry_id,)).fetchone()
        if r is None:
            raise NotFound(f"corpus entry {entry_id}")
        if r["status"] != "active":
            raise Conflict(f"corpus entry {entry_id} is already retired")
        con.execute("UPDATE regression_corpus SET status = 'retired', retired_by = ?, retired_at = ? WHERE id = ?",
                    (actor(), now(), entry_id))
        audit(con, "corpus.retire", "regression_corpus", entry_id, note=note)


def active_corpus(con: sqlite3.Connection, customer_id: int) -> tuple[list[dict[str, Any]], str]:
    """Active entries as ``[{id, sha}]`` and their fingerprint (changes whenever the corpus changes)."""
    entries = [{"id": r["id"], "sha": r["truth_sha256"]} for r in con.execute(
        "SELECT id, truth_sha256 FROM regression_corpus WHERE customer_id = ? AND status = 'active' ORDER BY id",
        (customer_id,))]
    return entries, _sha(json.dumps(entries, sort_keys=True))


# ---------------------------------------------------------------------------
# Regression runs (§23.3)
# ---------------------------------------------------------------------------


def request_run(con: sqlite3.Connection, profile_id: int) -> int:
    with tx(con, immediate=True):
        p = _profile(con, profile_id)
        entries, fp = active_corpus(con, p["customer_id"])
        if not entries:
            raise Conflict(f"{p['customer_code']} has no regression corpus yet: add approved orders or truth files")
        base = p["active_profile_id"] if p["active_profile_id"] != p["id"] else None
        rid = con.execute(
            "INSERT INTO regression_runs (customer_id, profile_id, profile_sha256, baseline_profile_id, corpus_json, "
            "corpus_fingerprint, status, requested_by, requested_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (p["customer_id"], p["id"], p["sha256"], base, _j(entries), fp, "queued", actor(), now())).lastrowid
        audit(con, "regression.request", "customer_profile", p["id"], run_id=rid, baseline=base,
              corpus_entries=len(entries))
    return rid


def claim_run(con: sqlite3.Connection, pid: int) -> sqlite3.Row | None:
    with tx(con, immediate=True):
        r = con.execute("SELECT * FROM regression_runs WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
        if r is None:
            return None
        con.execute("UPDATE regression_runs SET status = 'running', started_at = ?, worker_pid = ? WHERE id = ?",
                    (now(), pid, r["id"]))
    return con.execute("SELECT * FROM regression_runs WHERE id = ?", (r["id"],)).fetchone()


def recover_runs(con: sqlite3.Connection) -> int:
    """Runs left 'running' by a worker that stopped are queued again (they have no side effects)."""
    with tx(con, immediate=True):
        return con.execute("UPDATE regression_runs SET status = 'queued', started_at = NULL, worker_pid = NULL "
                           "WHERE status = 'running'").rowcount


def execute_run(con: sqlite3.Connection, settings: Settings, run: sqlite3.Row, parser, masters) -> None:
    """Parse each corpus document once, extract it with the candidate and the baseline profile, score both."""
    from po_core.learning import compare, metrics
    from po_core.pipeline import extract, rebuild
    from po_core.scoring import GroundTruth, score

    try:
        cand = _load_profile(_profile(con, run["profile_id"]))
        base_row = _profile(con, run["baseline_profile_id"]) if run["baseline_profile_id"] else None
        base = _load_profile(base_row) if base_row else None
        master, vid, _ids = masters.get(con)
        results, totals = [], {"documents": 0, "errors": 0, "regressions": 0, "improvements": 0}
        sums: dict[str, dict[str, int]] = {"candidate": {}, "baseline": {}}
        for ent in json.loads(run["corpus_json"]):
            row = con.execute("SELECT r.*, d.storage_path, d.original_name, d.content_type FROM regression_corpus r "
                              "JOIN documents d ON d.id = r.document_id WHERE r.id = ?", (ent["id"],)).fetchone()
            item: dict[str, Any] = {"entry_id": ent["id"], "document_id": row["document_id"],
                                    "document": row["original_name"], "truth_status": row["truth_status"]}
            totals["documents"] += 1
            try:
                truth = GroundTruth.model_validate_json(row["truth_json"])
                if row["content_type"] != "application/pdf" and settings.ocr_engine == "none":
                    raise RuntimeError("image documents need OCR (PO_OCR_ENGINE)")
                doc = parser.parse(settings.data_dir / row["storage_path"])

                def run_one(profile, _doc=doc, _truth=truth):
                    order = rebuild(extract(_doc, profile), profile, master, test_mode=True)
                    return score(order, _truth)

                cs = run_one(cand)
                bs = run_one(base) if base is not None else None
                item["candidate"] = metrics(cs)
                item["baseline"] = metrics(bs) if bs is not None else None
                item["changes"] = [{**c, "key": f"{ent['id']}:{c['key']}"} for c in compare(bs, cs)]
                item["silent_errors"] = [f"{f.scope}/{f.field}" for f in cs.silent_errors]
                for name, m in (("candidate", item["candidate"]), ("baseline", item["baseline"])):
                    for k, v in (m or {}).items():
                        sums[name][k] = sums[name].get(k, 0) + v
                totals["regressions"] += sum(c["kind"] == "regression" for c in item["changes"])
                totals["improvements"] += sum(c["kind"] == "improvement" for c in item["changes"])
            except Exception as e:  # one bad document does not stop the run; the gate refuses runs with errors
                item["error"] = f"{type(e).__name__}: {e}"[:300]
                totals["errors"] += 1
            results.append(item)
        summary = {**totals, "candidate": sums["candidate"], "baseline": sums["baseline"] if base else None,
                   "master_version_id": vid}
        with tx(con, immediate=True):
            con.execute("UPDATE regression_runs SET status = 'done', finished_at = ?, master_version_id = ?, "
                        "summary_json = ?, results_json = ? WHERE id = ?",
                        (now(), vid, _j(summary), _j(results), run["id"]))
            audit(con, "regression.done", "customer_profile", run["profile_id"], run_id=run["id"],
                  regressions=totals["regressions"], improvements=totals["improvements"], errors=totals["errors"])
        log.info("regression run %s: %d documents, %d regressions, %d improvements, %d errors", run["id"],
                 totals["documents"], totals["regressions"], totals["improvements"], totals["errors"])
    except Exception as e:
        log.warning("regression run %s failed: %s", run["id"], type(e).__name__)
        con.execute("UPDATE regression_runs SET status = 'failed', finished_at = ?, error = ? WHERE id = ?",
                    (now(), f"{type(e).__name__}: {e}"[:500], run["id"]))


def explain(con: sqlite3.Connection, run_id: int, key: str, reason: str) -> None:
    reason = (reason or "").strip()
    if not reason:
        raise Conflict("an explanation needs a reason")
    with tx(con, immediate=True):
        r = con.execute("SELECT * FROM regression_runs WHERE id = ?", (run_id,)).fetchone()
        if r is None:
            raise NotFound(f"regression run {run_id}")
        keys = {c["key"] for it in json.loads(r["results_json"] or "[]") for c in it.get("changes", [])
                if c["kind"] == "regression"}
        if key not in keys:
            raise Conflict(f"run {run_id} has no regression {key!r}")
        try:
            con.execute("INSERT INTO regression_explanations (run_id, item_key, reason, actor, at) VALUES (?,?,?,?,?)",
                        (run_id, key, reason, actor(), now()))
        except sqlite3.IntegrityError:
            raise Conflict(f"{key} is already explained") from None
        audit(con, "regression.explain", "customer_profile", r["profile_id"], run_id=run_id, key=key, reason=reason)


def gate(con: sqlite3.Connection, profile: sqlite3.Row) -> dict[str, Any]:
    """§8.1: may this version be approved? Raises Conflict with the reason, or returns what was checked."""
    entries, fp = active_corpus(con, profile["customer_id"])
    if not entries:
        return {"regression": "no regression corpus for this customer"}
    run = con.execute("SELECT * FROM regression_runs WHERE profile_id = ? AND status = 'done' AND profile_sha256 = ? "
                      "AND corpus_fingerprint = ? ORDER BY id DESC LIMIT 1",
                      (profile["id"], profile["sha256"], fp)).fetchone()
    if run is None:
        raise Conflict("run the regression corpus on this version first (§8.1): there is no finished run of this "
                       "exact content on the current corpus")
    results = json.loads(run["results_json"])
    errors = [it["document"] for it in results if it.get("error")]
    if errors:
        raise Conflict(f"regression run {run['id']} could not process {len(errors)} corpus document(s); fix or "
                       "retire them and run again")
    regs = {c["key"] for it in results for c in it.get("changes", []) if c["kind"] == "regression"}
    done = {r[0] for r in con.execute("SELECT item_key FROM regression_explanations WHERE run_id = ?", (run["id"],))}
    open_ = regs - done
    if open_:
        raise Conflict(f"regression run {run['id']} has {len(open_)} unexplained regression(s); explain each one "
                       "or fix the profile")
    return {"regression_run": run["id"], "regressions": len(regs), "corpus_entries": len(entries)}


# ---------------------------------------------------------------------------
# Suggestions (§17)
# ---------------------------------------------------------------------------


def record_suggestion(con: sqlite3.Connection, customer_id: int, s, *, document_id: int, extraction_id: int | None,
                      source: str, detail: dict[str, Any]) -> int:
    """Group by fingerprint: evidence is added to the existing suggestion; a new one is opened only if none exists
    (a rejected suggestion stays rejected; new evidence is still recorded on it). Call inside a transaction."""
    fp = s.fingerprint()
    r = con.execute("SELECT id FROM rule_suggestions WHERE customer_id = ? AND fingerprint = ? ORDER BY id DESC "
                    "LIMIT 1", (customer_id, fp)).fetchone()
    if r is None:
        sid = con.execute(
            "INSERT INTO rule_suggestions (customer_id, kind, target, key, value_json, replaces_json, fingerprint, "
            "description, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (customer_id, s.kind, s.target, s.key, _j(s.value), _j(s.replaces), fp, s.describe(), "open",
             now())).lastrowid
        audit(con, "suggestion.create", "rule_suggestion", sid, kind=s.kind, target=s.target, source=source,
              document_id=document_id)
    else:
        sid = r["id"]
    con.execute("INSERT INTO suggestion_evidence (suggestion_id, document_id, extraction_id, source, detail_json, "
                "actor, at) VALUES (?,?,?,?,?,?,?)",
                (sid, document_id, extraction_id, source, _j(detail), actor(), now()))
    return sid


def suggest_from_approval(con: sqlite3.Connection, doc_id: int, extraction_id: int) -> list[int]:
    """Confirmed dictionary corrections of an approved order -> suggestions. Call inside the approval transaction."""
    from po_core.learning import DICTIONARY_FIELDS, ConfirmedEdit, dictionary_suggestions

    e = con.execute("SELECT * FROM extractions WHERE id = ?", (extraction_id,)).fetchone()
    if e["kind"] != "review":
        return []
    prof = con.execute("SELECT * FROM customer_profiles WHERE id = ?", (e["profile_id"],)).fetchone()
    profile = _load_profile(prof)
    edits: list[tuple[str, ConfirmedEdit]] = []
    for r in con.execute("SELECT line_key, cells_json FROM order_lines WHERE extraction_id = ?", (extraction_id,)):
        for f, c in json.loads(r["cells_json"]).items():
            # LLM-applied cells are document text the profile already normalized: not a reviewer mapping
            if f in DICTIONARY_FIELDS and c.get("edit") and c["edit"].get("source", "reviewer") == "reviewer":
                edits.append((r["line_key"], ConfirmedEdit(f, c["edit"].get("original_raw"), c.get("value"))))
    out = []
    for s in dictionary_suggestions([e for _, e in edits], profile):
        lines = [k for k, ed in edits if ed.field == s.target and ed.original_raw
                 and " ".join(ed.original_raw.split()).casefold() == (s.key or "").casefold()]
        out.append(record_suggestion(con, prof["customer_id"], s, document_id=doc_id, extraction_id=extraction_id,
                                     source="approval", detail={"lines": lines, "profile_version": prof["version"]}))
    return out


def page_words(settings: Settings, doc: sqlite3.Row, page: int):
    """Text-layer words of one page (PDF points, top-left origin). Scanned pages have none."""
    from po_core.documents import PdfPlumberParser
    from po_core.learning import PageWord

    if doc["content_type"] != "application/pdf":
        return []
    parsed = PdfPlumberParser().parse(settings.data_dir / doc["storage_path"])
    return [PageWord(w.text, w.bbox.x0, w.bbox.top, w.bbox.x1, w.bbox.bottom)
            for p in parsed.pages if p.number == page for w in p.words]


def teach(con: sqlite3.Connection, settings: Settings, doc_id: int, revision: int, field: str, box: dict[str, Any],
          value: str | None, reason: str | None) -> tuple[int | None, int]:
    """§16.4: the box's text becomes the field's value on this order (a recorded correction) and a header suggestion
    for the profile. Returns (new revision or None when the profile has no such field, suggestion id)."""
    from po_core.learning import Box, header_suggestion, words_in
    from po_core.profiles.model import HeaderField

    from po_server.review_store import Change, apply_corrections

    if field not in {f.value for f in HeaderField}:
        raise Conflict(f"'{field}' is not a header field that can be taught")
    d = con.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if d is None:
        raise NotFound(f"document {doc_id}")
    if d["current_extraction_id"] != revision:
        raise Conflict(f"revision {revision} is not the current one; reload")
    e = con.execute("SELECT * FROM extractions WHERE id = ?", (revision,)).fetchone()
    prof = con.execute("SELECT * FROM customer_profiles WHERE id = ?", (e["profile_id"],)).fetchone()
    profile = _load_profile(prof)
    b = Box(page=int(box["page"]), x0=float(box["x0"]), top=float(box["top"]), x1=float(box["x1"]),
            bottom=float(box["bottom"]))
    if not (b.x1 > b.x0 and b.bottom > b.top):
        raise Conflict("draw a box with a width and a height")
    words = page_words(settings, d, b.page)
    text = " ".join(w.text for w in words_in(b, words)).strip()
    value = (value or "").strip() or text
    if not value:
        raise Conflict("no text found in the box (scanned page?); type the value")
    s = header_suggestion(field, b, words, profile)
    new_rev = None
    has_field = field in profile.header
    if has_field:
        why = (reason or "").strip() or f"taught from the document (page {b.page})"
        new_rev = apply_corrections(con, settings, doc_id, revision, [Change(op="setHeader", field=field,
                                                                              value=value)], why)
    with tx(con, immediate=True):
        sid = record_suggestion(con, d["customer_id"], s, document_id=doc_id, extraction_id=new_rev or revision,
                                source="teach", detail={"field": field, "box": box, "text_in_box": text,
                                                        "value": value, "profile_version": prof["version"]})
    return new_rev, sid


def apply_suggestions(con: sqlite3.Connection, customer_code: str, ids: list[int], note: str | None) -> int:
    """Approved suggestions -> one new draft profile version, based on the active approved version (or the newest
    version when none is approved). Returns the new profile id."""
    from po_core.learning import Suggestion
    from po_core.learning import apply_suggestions as apply

    from po_server import profile_store

    c = _customer(con, customer_code)
    if not ids:
        raise Conflict("select at least one suggestion")
    rows = [con.execute("SELECT * FROM rule_suggestions WHERE id = ?", (i,)).fetchone() for i in dict.fromkeys(ids)]
    for i, r in zip(dict.fromkeys(ids), rows, strict=True):
        if r is None:
            raise NotFound(f"suggestion {i}")
        if r["customer_id"] != c["id"]:
            raise Conflict(f"suggestion {i} belongs to another customer")
        if r["status"] != "open":
            raise Conflict(f"suggestion {i} is {r['status']}")
    base_id = c["active_profile_id"] or con.execute(
        "SELECT id FROM customer_profiles WHERE customer_id = ? ORDER BY version DESC LIMIT 1",
        (c["id"],)).fetchone()[0]
    base = _profile(con, base_id)
    sugg = [Suggestion(kind=r["kind"], target=r["target"], key=r["key"], value=json.loads(r["value_json"]),
                       replaces=json.loads(r["replaces_json"])) for r in rows]
    try:
        data = apply(json.loads(base["profile_json"]), sugg)
    except ValueError as e:
        raise Conflict(str(e)) from None
    text = note or "From suggestions " + ", ".join(f"#{r['id']}" for r in rows)
    pid = profile_store.create_version(con, customer_code, data=data, based_on_id=base_id, note=text[:500])
    with tx(con, immediate=True):
        for r in rows:
            con.execute("UPDATE rule_suggestions SET status = 'approved', decided_by = ?, decided_at = ?, "
                        "result_profile_id = ? WHERE id = ?", (actor(), now(), pid, r["id"]))
            audit(con, "suggestion.approve", "rule_suggestion", r["id"], result_profile_id=pid)
    return pid


def reject_suggestion(con: sqlite3.Connection, sid: int, reason: str | None) -> None:
    reason = (reason or "").strip()
    if not reason:
        raise Conflict("rejecting a suggestion needs a reason")
    with tx(con, immediate=True):
        r = con.execute("SELECT * FROM rule_suggestions WHERE id = ?", (sid,)).fetchone()
        if r is None:
            raise NotFound(f"suggestion {sid}")
        if r["status"] != "open":
            raise Conflict(f"suggestion {sid} is {r['status']}")
        con.execute("UPDATE rule_suggestions SET status = 'rejected', decided_by = ?, decided_at = ?, "
                    "decision_reason = ? WHERE id = ?", (actor(), now(), reason, sid))
        audit(con, "suggestion.reject", "rule_suggestion", sid, reason=reason)
