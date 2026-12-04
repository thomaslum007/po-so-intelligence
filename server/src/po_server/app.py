"""FastAPI application: REST API ``/api/v1`` (§22) and, when built, the web app.

Security (§20), single workstation with no login (§4 Mode A):
- loopback bind only (``Settings``), Host header allowlist (DNS rebinding);
- every state-changing request must carry the ``X-PO-Client`` header. Browsers cannot add it cross-site without a
  CORS preflight, which this server never approves, so other web pages cannot drive the API;
- uploads are streamed to disk with a hard size limit and typed by magic bytes; stored names come from the hash.
"""


import json
import logging
import sqlite3
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

import po_server
from po_server import export_store, learning_store, llm_store, master_store, profile_store, review_store, store
from po_server.db import connect, migrate
from po_server.settings import Settings
from po_server.supervisor import Supervisor

log = logging.getLogger("po_server.api")
access = logging.getLogger("po_server.access")
CLIENT_HEADER = "x-po-client"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


# ---------------------------------------------------------------------------
# Response models (they also document the API in OpenAPI)
# ---------------------------------------------------------------------------


class Health(BaseModel):
    status: str
    version: str
    core_version: str
    database: str
    worker: str
    ocr_engine: str
    queue: dict[str, int]
    allow_blocking_override: bool
    llm_engine: str = "none"  # ADR-011: "none" = LLM assistance off
    llm_model: str | None = None


class ProfileOut(BaseModel):
    id: int
    customer_code: str
    version: int
    status: str
    is_active: bool
    sha256: str
    source: str | None
    imported_at: str
    created_by: str | None
    updated_at: str | None
    approved_by: str | None
    approved_at: str | None
    retired_at: str | None
    based_on_id: int | None
    note: str | None


class ProfileDetail(ProfileOut):
    profile: dict[str, Any]


class CustomerOut(BaseModel):
    id: int
    code: str
    name: str | None
    latest_profile: ProfileOut | None
    active_profile: ProfileOut | None


class CustomerIn(BaseModel):
    code: Annotated[str, Field(pattern=r"^[A-Z0-9_\-]{1,40}$")]
    name: Annotated[str | None, Field(max_length=200)] = None


class NewProfileIn(BaseModel):
    """Either the full profile JSON or the id of a version of the same customer to copy."""

    profile: dict[str, Any] | None = None
    based_on_id: int | None = None
    note: Annotated[str | None, Field(max_length=500)] = None


class ProfileUpdateIn(BaseModel):
    profile: dict[str, Any]
    expected_sha256: str | None = None


class NoteIn(BaseModel):
    note: Annotated[str | None, Field(max_length=500)] = None


class Problem(BaseModel):
    path: str
    message: str


class ValidationOut(BaseModel):
    valid: bool
    problems: list[Problem]


class TemplateOut(BaseModel):
    id: int
    name: str
    version: int
    status: str
    format: str
    description: str
    sha256: str
    source: str | None
    created_by: str
    created_at: str


class TemplateDetail(TemplateOut):
    template: dict[str, Any]


class CandidateOut(BaseModel):
    document_id: int
    original_name: str
    customer_code: str
    po_number: str | None
    approved_at: str
    approver: str
    line_count: int


class ExportIn(BaseModel):
    template_id: int
    document_ids: Annotated[list[int] | None, Field(max_length=500)] = None  # None: every match of the filter
    customer: Annotated[str | None, Field(max_length=64)] = None
    approved_from: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None
    approved_to: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None
    include_unapproved: bool = False  # §18.3: explicit, logged, watermarked test option
    reason: Annotated[str | None, Field(max_length=500)] = None


class ExportOut(BaseModel):
    id: int
    template_id: int
    template_name: str
    template_version: int
    format: str
    include_unapproved: bool
    reason: str | None
    filter: dict[str, Any]
    document_ids: list[int]
    extraction_ids: list[int]
    row_count: int
    file_name: str
    sha256: str
    size_bytes: int
    actor: str
    at: str


class CorpusEntryOut(BaseModel):
    id: int
    customer_code: str
    document_id: int
    original_name: str
    truth_status: str
    source: str
    status: str
    note: str | None
    header_fields: int
    lines: int
    added_by: str
    added_at: str
    retired_by: str | None
    retired_at: str | None


class CorpusIn(BaseModel):
    document_id: int
    truth: dict[str, Any] | None = None  # None: the approved order is the ground truth
    note: Annotated[str | None, Field(max_length=500)] = None


class RunOut(BaseModel):
    id: int
    profile_id: int
    profile_version: int
    profile_sha256: str
    content_current: bool  # the profile still has the content that was run
    baseline_profile_id: int | None
    baseline_version: int | None
    master_version_id: int | None
    corpus_entries: int
    corpus_current: bool  # the customer's corpus has not changed since
    status: str
    requested_by: str
    requested_at: str
    started_at: str | None
    finished_at: str | None
    error: str | None
    summary: dict[str, Any] | None


class ExplanationOut(BaseModel):
    item_key: str
    reason: str
    actor: str
    at: str


class RunDetail(RunOut):
    results: list[dict[str, Any]]
    explanations: list[ExplanationOut]


class ExplainIn(BaseModel):
    key: Annotated[str, Field(max_length=300)]
    reason: Annotated[str, Field(max_length=500)]


class GateOut(BaseModel):
    ok: bool
    detail: str


class SuggestionOut(BaseModel):
    id: int
    customer_code: str
    kind: str
    target: str
    key: str | None
    value: Any
    replaces: Any
    description: str
    status: str
    evidence_count: int
    created_at: str
    decided_by: str | None
    decided_at: str | None
    decision_reason: str | None
    result_profile_id: int | None


class EvidenceOut(BaseModel):
    document_id: int
    original_name: str
    extraction_id: int | None
    source: str
    detail: dict[str, Any]
    actor: str
    at: str


class SuggestionDetail(SuggestionOut):
    evidence: list[EvidenceOut]


class ApplySuggestionsIn(BaseModel):
    ids: Annotated[list[int], Field(min_length=1, max_length=200)]
    note: Annotated[str | None, Field(max_length=500)] = None


class ReasonIn(BaseModel):
    reason: Annotated[str | None, Field(max_length=500)] = None


class TeachIn(BaseModel):
    revision: int
    field: Annotated[str, Field(max_length=40)]
    page: Annotated[int, Field(ge=1)]
    x0: float
    top: float
    x1: float
    bottom: float
    value: Annotated[str | None, Field(max_length=500)] = None
    reason: Annotated[str | None, Field(max_length=500)] = None


class DiffOut(BaseModel):
    path: str
    change: str
    old: Any
    new: Any


class AuditOut(BaseModel):
    id: int
    at: str
    actor: str
    action: str
    entity: str
    entity_id: int | None
    detail: dict[str, Any]


class MasterVersionOut(BaseModel):
    id: int
    status: str
    source_name: str
    sha256: str
    created_by: str
    created_at: str
    activated_by: str | None
    activated_at: str | None
    retired_at: str | None
    counts: dict[str, int]
    error_count: int
    warning_count: int


class MasterProblem(BaseModel):
    level: str
    code: str
    message: str
    sheet: str | None
    row: int | None
    column: str | None


class MasterVersionDetail(MasterVersionOut):
    problems: list[MasterProblem]


class RowsOut(BaseModel):
    total: int
    rows: list[dict[str, Any]]


class OverrideIn(BaseModel):
    item: Annotated[str, Field(min_length=1, max_length=100)]
    from_uom: Annotated[str, Field(min_length=1, max_length=20)]
    to_uom: Annotated[str, Field(min_length=1, max_length=20)]
    factor: Annotated[str, Field(min_length=1, max_length=30, description='exact decimal, e.g. "12" or "12.5"')]
    effective_from: str | None = None
    reason: Annotated[str | None, Field(max_length=500)] = None


class OverrideOut(BaseModel):
    id: int
    customer_code: str
    item: str
    from_uom: str
    to_uom: str
    factor: str
    level_version: int
    effective_from: str | None
    status: str
    reason: str | None
    created_by: str
    created_at: str
    approved_by: str | None
    approved_at: str | None
    retired_at: str | None


class DocumentOut(BaseModel):
    id: int
    original_name: str
    content_type: str
    size_bytes: int
    sha256: str
    customer_code: str
    profile_version: int
    profile_status: str
    test_mode: bool
    status: str
    uploaded_by: str
    uploaded_at: str
    updated_at: str
    error: str | None
    current_extraction_id: int | None
    line_count: int | None
    blocking_count: int | None
    duplicate_of: list[int]


class TaskOut(BaseModel):
    id: int
    document_id: int
    kind: str
    status: str
    attempts: int
    max_attempts: int
    cancel_requested: bool
    created_at: str
    started_at: str | None
    finished_at: str | None
    error: str | None


class IssueOut(BaseModel):
    seq: int
    code: str
    severity: str
    blocking: bool
    message: str
    field: str | None
    line_no: int | None
    evidence: dict[str, Any]
    recommended_action: str | None


class PageOut(BaseModel):
    page_no: int
    width: float
    height: float
    rotation: int
    word_count: int
    text_layer: str
    text_layer_reasons: list[str]
    ocr_words: int
    deskew_degrees: float


class LineOut(BaseModel):
    line_no: int
    key: str | None
    source_row: int | None
    product_group_id: str | None
    sku_key: str | None
    ordered_quantity: str | None
    ordered_uom: str | None
    base_quantity: str | None
    base_uom: str | None
    cells: dict[str, Any]
    conversion: dict[str, Any] | None


class ReconOut(BaseModel):
    check: str
    label: str
    status: str
    detail: str
    lines: list[int]


class DecisionOut(BaseModel):
    id: int
    decision: str
    extraction_id: int
    actor: str
    at: str
    reason: str | None
    overridden_issues: list[dict[str, Any]]
    snapshot: dict[str, Any] | None


class RevisionOut(BaseModel):
    id: int
    kind: str
    parent_extraction_id: int | None
    root_extraction_id: int | None
    created_at: str
    line_count: int
    issue_count: int
    blocking_count: int
    is_current: bool
    correctable: bool


class CorrectionOut(BaseModel):
    id: int
    document_id: int
    root_extraction_id: int
    made_on_extraction_id: int
    result_extraction_id: int
    op: str
    line_key: str | None
    field: str | None
    after_key: str | None
    old_raw: str | None
    old_value: Any
    new_raw: str | None
    reason: str | None
    actor: str
    at: str
    source: str = "reviewer"  # "llm": the text came from an applied LLM proposal (ADR-011)
    llm_job_id: int | None = None


class LlmJobOut(BaseModel):
    id: int
    kind: str
    customer: str
    document_id: int | None
    extraction_id: int | None
    input: dict[str, Any]
    status: str
    model: str | None
    requested_by: str
    requested_at: str
    started_at: str | None
    finished_at: str | None
    seconds: float | None
    output: Any
    error: str | None
    result_profile_id: int | None
    applied: list[dict[str, Any]] = []


class ProposalIn(BaseModel):
    revision: int
    page: int = Field(default=1, ge=1, le=500)


class ExplainIssueIn(BaseModel):
    revision: int
    seq: int


class ApplyProposalIn(BaseModel):
    revision: int
    header: bool = True
    lines: bool = True
    reason: str = Field(min_length=1, max_length=500)


class SampleOut(BaseModel):
    id: int
    sha256: str
    original_name: str
    size_bytes: int
    uploaded_by: str
    uploaded_at: str


class BootstrapIn(BaseModel):
    sample_ids: list[int] = Field(min_length=2, max_length=5)


class ChangeIn(BaseModel):
    """``setHeader`` (field, value), ``setLine`` (line, field, value), ``addLine`` (after, cells),
    ``deleteLine`` (line), ``ackIssue`` (field = issue code; reading problems only, needs the batch reason).
    Values are typed in canonical form: numbers ``1234.5``, dates ``YYYY-MM-DD``."""

    op: Literal["setHeader", "setLine", "addLine", "deleteLine", "ackIssue"]
    line: Annotated[str | None, Field(max_length=20)] = None
    field: Annotated[str | None, Field(max_length=60)] = None
    value: Annotated[str | None, Field(max_length=500)] = None
    after: Annotated[str | None, Field(max_length=20)] = None
    cells: dict[str, Annotated[str | None, Field(max_length=500)]] | None = None


class CorrectionsIn(BaseModel):
    revision: int = Field(description="the extraction id the changes were made on (stale-edit check)")
    reason: Annotated[str | None, Field(max_length=500)] = None
    changes: Annotated[list[ChangeIn], Field(min_length=1, max_length=500)]


class DecisionIn(BaseModel):
    revision: int
    reason: Annotated[str | None, Field(max_length=1000)] = None


class OrderOut(BaseModel):
    document_id: int
    extraction_id: int
    created_at: str
    core_version: str
    parser: str
    test_mode: bool
    seconds: float
    header: dict[str, Any]
    product_groups: list[Any]
    comments: list[Any]
    lines: list[LineOut]
    issues: list[IssueOut]
    pages: list[PageOut]
    kind: str
    parent_extraction_id: int | None
    root_extraction_id: int | None
    is_current: bool
    correctable: bool
    profile_id: int
    master_version_id: int | None
    reconciliation: list[ReconOut]
    decision: DecisionOut | None


class ActionOut(BaseModel):
    status: str
    task_id: int | None = None


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    for d in (settings.data_dir, settings.documents_dir, settings.tmp_dir):
        d.mkdir(parents=True, exist_ok=True)
    con = connect(settings.db_path)
    migrate(con)
    if settings.import_profiles_on_start and settings.profiles_dir.is_dir():
        r = store.import_profiles(con, settings.profiles_dir)
        log.info("profiles: %d added, %d unchanged, %d refused", len(r.added), len(r.unchanged), len(r.refused))
    if settings.import_profiles_on_start and settings.export_templates_dir.is_dir():
        a, u, f = export_store.import_templates(con, settings.export_templates_dir)
        log.info("export templates: %d added, %d unchanged, %d refused %s", len(a), len(u), len(f), f)
    con.close()
    sup = Supervisor(settings) if settings.start_worker else None

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if sup:
            sup.start()
        yield
        if sup:
            sup.stop()

    app = FastAPI(title="PO/SO Intelligence", version=po_server.__version__, lifespan=lifespan,
                  docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.supervisor = sup
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "::1"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in SAFE_METHODS and request.url.path.startswith("/api/") \
                and request.headers.get(CLIENT_HEADER) != "1":
            return JSONResponse({"detail": f"missing {CLIENT_HEADER} header"}, status_code=403)
        resp = await call_next(request)
        # Own access log: path only. The query string can carry an uploaded file's name (§20: no document data).
        if request.url.path.startswith("/api/"):
            access.info("%s %s %s", request.method, request.url.path, resp.status_code)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; "
                                "style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; frame-ancestors 'none'")
        return resp

    def db() -> Iterator[sqlite3.Connection]:
        c = connect(settings.db_path)
        try:
            yield c
        finally:
            c.close()

    Db = Annotated[sqlite3.Connection, Depends(db)]

    @app.exception_handler(store.NotFound)
    async def _nf(_r: Request, e: store.NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=404)

    @app.exception_handler(export_store.ExportProblems)
    async def _xp(_r: Request, e: export_store.ExportProblems) -> JSONResponse:
        return JSONResponse({"detail": f"export not written: {e}", "problems": e.problems}, status_code=422)

    @app.exception_handler(store.Conflict)
    async def _cf(_r: Request, e: store.Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=409)

    api = "/api/v1"

    @app.get(f"{api}/health", response_model=Health, tags=["system"])
    def health(con: Db) -> Health:
        counts = {r["status"]: r["n"] for r in con.execute(
            "SELECT status, COUNT(*) AS n FROM processing_tasks GROUP BY status")}
        import po_core

        database = "ok" if con.execute("SELECT 1").fetchone()[0] == 1 else "error"
        worker = "disabled" if sup is None else (sup.broken and "broken") or ("running" if sup.alive else "stopped")
        ok = database == "ok" and worker in ("running", "disabled")
        return Health(status="ok" if ok else "degraded", version=po_server.__version__,
                      core_version=po_core.__version__, database=database, worker=worker,
                      ocr_engine=settings.ocr_engine, queue=counts,
                      allow_blocking_override=settings.allow_blocking_override, llm_engine=settings.llm_engine,
                      llm_model=None if settings.llm_engine == "none" else settings.llm_model)

    # -- customers and profiles ------------------------------------------------------------------------------

    PROFILE_SQL = ("SELECT p.*, c.code AS customer_code, COALESCE(c.active_profile_id = p.id, 0) AS is_active "
                   "FROM customer_profiles p JOIN customers c ON c.id = p.customer_id")

    def _profile(r: sqlite3.Row | None) -> ProfileOut | None:
        if r is None:
            return None
        return ProfileOut(id=r["id"], customer_code=r["customer_code"], version=r["version"], status=r["status"],
                          is_active=bool(r["is_active"]), sha256=r["sha256"], source=r["source"],
                          imported_at=r["imported_at"], created_by=r["created_by"], updated_at=r["updated_at"],
                          approved_by=r["approved_by"], approved_at=r["approved_at"], retired_at=r["retired_at"],
                          based_on_id=r["based_on_id"], note=r["note"])

    def _profile_detail(con: sqlite3.Connection, pid: int) -> ProfileDetail:
        r = con.execute(f"{PROFILE_SQL} WHERE p.id = ?", (pid,)).fetchone()
        if r is None:
            raise store.NotFound(f"profile {pid}")
        p = _profile(r)
        assert p is not None
        return ProfileDetail(**p.model_dump(), profile=json.loads(r["profile_json"]))

    @app.get(f"{api}/customers", response_model=list[CustomerOut], tags=["customers"])
    def customers(con: Db) -> list[CustomerOut]:
        out = []
        for c in con.execute("SELECT * FROM customers ORDER BY code").fetchall():
            latest = con.execute(f"{PROFILE_SQL} WHERE p.customer_id = ? ORDER BY p.version DESC LIMIT 1",
                                 (c["id"],)).fetchone()
            active = None
            if c["active_profile_id"]:
                active = con.execute(f"{PROFILE_SQL} WHERE p.id = ?", (c["active_profile_id"],)).fetchone()
            out.append(CustomerOut(id=c["id"], code=c["code"], name=c["name"], latest_profile=_profile(latest),
                                   active_profile=_profile(active)))
        return out

    @app.post(f"{api}/customers", response_model=CustomerOut, status_code=201, tags=["customers"])
    def create_customer(body: CustomerIn, con: Db) -> CustomerOut:
        cid = profile_store.create_customer(con, body.code, body.name)
        return CustomerOut(id=cid, code=body.code, name=body.name, latest_profile=None, active_profile=None)

    @app.get(f"{api}/customers/{{code}}/profiles", response_model=list[ProfileOut], tags=["profiles"])
    def customer_profiles(code: str, con: Db) -> list[ProfileOut]:
        rows = con.execute(f"{PROFILE_SQL} WHERE c.code = ? ORDER BY p.version DESC", (code,)).fetchall()
        if not rows and con.execute("SELECT 1 FROM customers WHERE code = ?", (code,)).fetchone() is None:
            raise store.NotFound(f"customer {code!r}")
        return [_profile(r) for r in rows]  # type: ignore[misc]

    @app.post(f"{api}/customers/{{code}}/profiles", response_model=ProfileDetail, status_code=201,
              tags=["profiles"])
    def create_profile(code: str, body: NewProfileIn, con: Db) -> ProfileDetail:
        """New draft version, from content or as a copy of an existing version. The version number is assigned."""
        pid = profile_store.create_version(con, code, body.profile, body.based_on_id, body.note)
        return _profile_detail(con, pid)

    @app.get(f"{api}/profiles/schema", tags=["profiles"])
    def profile_schema() -> dict[str, Any]:
        """JSON Schema for profiles (§8.3), for the editor."""
        from po_core.profiles.loader import profile_json_schema

        return profile_json_schema()

    @app.post(f"{api}/profiles/validate", response_model=ValidationOut, tags=["profiles"])
    def validate_profile(body: dict[str, Any]) -> ValidationOut:
        from po_core.profiles.loader import profile_problems

        probs = profile_problems(body)
        return ValidationOut(valid=not probs, problems=[Problem(**p) for p in probs])

    @app.get(f"{api}/profiles/{{pid}}", response_model=ProfileDetail, tags=["profiles"])
    def get_profile(pid: int, con: Db) -> ProfileDetail:
        return _profile_detail(con, pid)

    @app.put(f"{api}/profiles/{{pid}}", response_model=ProfileDetail, tags=["profiles"])
    def update_profile(pid: int, body: ProfileUpdateIn, con: Db) -> ProfileDetail:
        """Only draft and testing versions change; a testing version goes back to draft."""
        profile_store.update(con, pid, body.profile, body.expected_sha256)
        return _profile_detail(con, pid)

    # registered before the generic /profiles/{pid}/{action} route, which would otherwise match it
    @app.post(f"{api}/profiles/{{pid}}/regression-run", response_model=RunOut, status_code=202,
              tags=["regression"])
    def request_regression(pid: int, con: Db) -> RunOut:
        """Queue a run of this version's current content over the customer's corpus (the worker runs it)."""
        return _run(con, _get_run(con, learning_store.request_run(con, pid)))

    @app.post(f"{api}/profiles/{{pid}}/{{action}}", response_model=ProfileDetail, tags=["profiles"])
    def profile_action(pid: int, con: Db,
                       action: Literal["start-testing", "submit-approval", "withdraw", "approve", "retire",
                                       "rollback"],
                       body: NoteIn | None = None) -> ProfileDetail:
        """§8.1 lifecycle. ``approve`` makes the version the customer's active one and retires the previous one;
        ``rollback`` re-activates an earlier approved version. ``approve`` passes the §8.1 regression gate first (see
        ``GET /profiles/{pid}/gate``)."""
        profile_store.transition(con, pid, action, body.note if body else None)
        return _profile_detail(con, pid)

    @app.get(f"{api}/audit", response_model=list[AuditOut], tags=["system"])
    def audit_events(con: Db, entity: str | None = None, entity_id: int | None = None,
                     limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> list[AuditOut]:
        q, args = "SELECT * FROM audit_events WHERE 1 = 1", []
        if entity:
            q, args = q + " AND entity = ?", [*args, entity]
        if entity_id is not None:
            q, args = q + " AND entity_id = ?", [*args, entity_id]
        return [AuditOut(id=r["id"], at=r["at"], actor=r["actor"], action=r["action"], entity=r["entity"],
                         entity_id=r["entity_id"], detail=json.loads(r["detail_json"]))
                for r in con.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit))]

    # -- master data -----------------------------------------------------------------------------------------

    def _mv(r: sqlite3.Row) -> MasterVersionOut:
        probs = json.loads(r["problems_json"])
        return MasterVersionOut(
            id=r["id"], status=r["status"], source_name=r["source_name"], sha256=r["sha256"],
            created_by=r["created_by"], created_at=r["created_at"], activated_by=r["activated_by"],
            activated_at=r["activated_at"], retired_at=r["retired_at"], counts=json.loads(r["counts_json"]),
            error_count=sum(p["level"] == "error" for p in probs),
            warning_count=sum(p["level"] == "warning" for p in probs))

    def _get_mv(con: sqlite3.Connection, vid: int) -> sqlite3.Row:
        r = con.execute("SELECT * FROM master_versions WHERE id = ?", (vid,)).fetchone()
        if r is None:
            raise store.NotFound(f"master version {vid}")
        return r

    def _mv_detail(con: sqlite3.Connection, vid: int) -> MasterVersionDetail:
        r = _get_mv(con, vid)
        return MasterVersionDetail(**_mv(r).model_dump(),
                                   problems=[MasterProblem(**p) for p in json.loads(r["problems_json"])])

    @app.post(f"{api}/master/import", response_model=MasterVersionDetail, status_code=201, tags=["master data"],
              openapi_extra={"requestBody": {"required": True, "content": {
                  "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
    async def master_import(request: Request, con: Db,
                            filename: Annotated[str, Query(min_length=1, max_length=255)]) -> MasterVersionDetail:
        """Upload a master data workbook (docs/MASTER_DATA_FORMAT.md) as the raw body. It is stored as a new
        version: ``draft`` if it has no errors, otherwise ``invalid`` with its problem list. Nothing is activated."""
        from po_core.masterdata.importer import MAX_FILE_BYTES

        tmp = settings.tmp_dir / f"master-{uuid.uuid4().hex}.xlsx"
        size = 0
        try:
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise HTTPException(413, f"file is larger than the limit of {MAX_FILE_BYTES} bytes")
                    f.write(chunk)
            with tmp.open("rb") as f:
                if f.read(4) != b"PK\x03\x04":
                    raise HTTPException(415, "master data must be an .xlsx workbook")
            name = Path(filename.replace("\\", "/")).name or "master.xlsx"
            try:
                vid = master_store.import_master(con, tmp, name)
            except Exception as e:  # a corrupt workbook: report the kind of error, never its content
                raise HTTPException(400, f"the workbook could not be read ({type(e).__name__})") from None
        finally:
            tmp.unlink(missing_ok=True)
        log.info("master data import %s: %d bytes", vid, size)
        return _mv_detail(con, vid)

    @app.get(f"{api}/master/versions", response_model=list[MasterVersionOut], tags=["master data"])
    def master_versions(con: Db) -> list[MasterVersionOut]:
        return [_mv(r) for r in con.execute("SELECT * FROM master_versions ORDER BY id DESC").fetchall()]

    @app.get(f"{api}/master/versions/{{vid}}", response_model=MasterVersionDetail, tags=["master data"])
    def master_version(vid: int, con: Db) -> MasterVersionDetail:
        return _mv_detail(con, vid)

    @app.post(f"{api}/master/versions/{{vid}}/activate", response_model=MasterVersionDetail, tags=["master data"])
    def master_activate(vid: int, con: Db) -> MasterVersionDetail:
        """Make this version the one the worker uses; the previously active version is retired."""
        master_store.activate(con, vid)
        return _mv_detail(con, vid)

    # fixed allowlist: no request text ever becomes an SQL identifier
    master_tables = {"uoms": ("master_uoms", "code", "code"), "products": ("master_products", "code", "code"),
                     "variants": ("master_variants", "sku_key", "sku_key"),
                     "pack-levels": ("master_pack_levels", "item, id", "item")}

    @app.get(f"{api}/master/versions/{{vid}}/{{table}}", response_model=RowsOut, tags=["master data"])
    def master_rows(vid: int, table: Literal["uoms", "products", "variants", "pack-levels"], con: Db,
                    q: Annotated[str | None, Query(max_length=100, description="key prefix")] = None,
                    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
                    offset: Annotated[int, Query(ge=0)] = 0) -> RowsOut:
        _get_mv(con, vid)
        name, order_by, key = master_tables[table]
        where, args = "version_id = ?", [vid]
        if q:
            esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where, args = f"{where} AND {key} LIKE ? ESCAPE '\\'", [*args, esc + "%"]
        total = con.execute(f"SELECT COUNT(*) FROM {name} WHERE {where}", args).fetchone()[0]
        rows = con.execute(f"SELECT * FROM {name} WHERE {where} ORDER BY {order_by} LIMIT ? OFFSET ?",
                           (*args, limit, offset)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("version_id")
            if "sellable_uoms_json" in d:
                d["sellable_uoms"] = json.loads(d.pop("sellable_uoms_json"))
            if "is_base" in d:
                d["is_base"] = bool(d["is_base"])
            out.append(d)
        return RowsOut(total=total, rows=out)

    override_sql = ("SELECT o.*, c.code AS customer_code FROM customer_pack_overrides o "
                    "JOIN customers c ON c.id = o.customer_id")

    def _ov(r: sqlite3.Row) -> OverrideOut:
        return OverrideOut(**{k: r[k] for k in OverrideOut.model_fields})

    @app.get(f"{api}/pack-overrides", response_model=list[OverrideOut], tags=["master data"])
    def pack_overrides(con: Db, customer_code: str | None = None) -> list[OverrideOut]:
        if customer_code:
            rows = con.execute(f"{override_sql} WHERE c.code = ? ORDER BY o.id DESC", (customer_code,))
        else:
            rows = con.execute(f"{override_sql} ORDER BY o.id DESC")
        return [_ov(r) for r in rows.fetchall()]

    @app.post(f"{api}/customers/{{code}}/pack-overrides", response_model=OverrideOut, status_code=201,
              tags=["master data"])
    def create_pack_override(code: str, body: OverrideIn, con: Db) -> OverrideOut:
        """§12.3 customer-specific pack level. Created as a draft and checked against the active master data, so it
        cannot make conversions inconsistent. The worker uses it only after approval."""
        oid = master_store.create_override(con, code, item=body.item, from_uom=body.from_uom, to_uom=body.to_uom,
                                           factor=body.factor, reason=body.reason,
                                           effective_from=body.effective_from)
        return _ov(con.execute(f"{override_sql} WHERE o.id = ?", (oid,)).fetchone())

    @app.post(f"{api}/pack-overrides/{{oid}}/{{action}}", response_model=OverrideOut, tags=["master data"])
    def pack_override_action(oid: int, action: Literal["approve", "retire"], con: Db) -> OverrideOut:
        master_store.set_override_status(con, oid, action)
        return _ov(con.execute(f"{override_sql} WHERE o.id = ?", (oid,)).fetchone())

    # -- documents -------------------------------------------------------------------------------------------

    def _doc(con: sqlite3.Connection, r: sqlite3.Row) -> DocumentOut:
        e = None
        if r["current_extraction_id"]:
            e = con.execute("SELECT line_count, blocking_count FROM extractions WHERE id = ?",
                            (r["current_extraction_id"],)).fetchone()
        dups = [x["id"] for x in con.execute("SELECT id FROM documents WHERE sha256 = ? AND id <> ? ORDER BY id",
                                             (r["sha256"], r["id"]))]
        return DocumentOut(
            id=r["id"], original_name=r["original_name"], content_type=r["content_type"], size_bytes=r["size_bytes"],
            sha256=r["sha256"], customer_code=r["customer_code"], profile_version=r["profile_version"],
            profile_status=r["profile_status"], test_mode=bool(r["test_mode"]), status=r["status"],
            uploaded_by=r["uploaded_by"], uploaded_at=r["uploaded_at"], updated_at=r["updated_at"], error=r["error"],
            current_extraction_id=r["current_extraction_id"], line_count=e["line_count"] if e else None,
            blocking_count=e["blocking_count"] if e else None, duplicate_of=dups)

    DOC_SQL = ("SELECT d.*, c.code AS customer_code, p.version AS profile_version, p.status AS profile_status "
               "FROM documents d JOIN customers c ON c.id = d.customer_id "
               "JOIN customer_profiles p ON p.id = d.profile_id")

    def _get_doc(con: sqlite3.Connection, doc_id: int) -> sqlite3.Row:
        r = con.execute(f"{DOC_SQL} WHERE d.id = ?", (doc_id,)).fetchone()
        if r is None:
            raise store.NotFound(f"document {doc_id}")
        return r

    @app.post(f"{api}/documents/upload", response_model=DocumentOut, status_code=201, tags=["documents"],
              openapi_extra={"requestBody": {"required": True, "content": {
                  "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
    async def upload(request: Request, con: Db, customer_code: Annotated[str, Query(max_length=40)],
                     filename: Annotated[str, Query(min_length=1, max_length=255)],
                     test_mode: bool = False, profile_id: int | None = None) -> DocumentOut:
        """Upload one file as the raw request body. The user selects the customer (§19); processing is queued.
        Production uses the customer's active approved profile (409 if there is none); test mode may pick any
        version that is not retired with ``profile_id`` (default: the newest)."""
        from po_core.documents import IntakeError, inspect_file

        store.profile_for_upload(con, customer_code, test_mode, profile_id)  # 404/409 before reading the body
        limit = settings.max_upload_bytes
        tmp = settings.tmp_dir / f"upload-{uuid.uuid4().hex}"
        size = 0
        try:
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, f"file is larger than the limit of {limit} bytes")
                    f.write(chunk)
            try:
                info = inspect_file(tmp, max_bytes=limit)
            except IntakeError as e:
                raise HTTPException(415 if "content type" in str(e) else 400, str(e)) from None
            name = Path(filename.replace("\\", "/")).name or "upload"  # display only, never used as a path
            rel = store.store_original(settings, tmp, info.sha256, info.content_type)
            doc_id = store.create_document(con, settings, sha256=info.sha256, name=name,
                                           content_type=info.content_type, size=info.size, storage_path=rel,
                                           customer_code=customer_code, test_mode=test_mode,
                                           profile_id=profile_id)
        finally:
            tmp.unlink(missing_ok=True)
        log.info("document %s uploaded: %s…, %d bytes, customer %s", doc_id, info.sha256[:12], info.size,
                 customer_code)
        return _doc(con, _get_doc(con, doc_id))

    @app.get(f"{api}/documents", response_model=list[DocumentOut], tags=["documents"])
    def documents(con: Db, status: str | None = None, limit: Annotated[int, Query(ge=1, le=500)] = 100,
                  ) -> list[DocumentOut]:
        if status:
            rows = con.execute(f"{DOC_SQL} WHERE d.status = ? ORDER BY d.id DESC LIMIT ?", (status, limit))
        else:
            rows = con.execute(f"{DOC_SQL} ORDER BY d.id DESC LIMIT ?", (limit,))
        return [_doc(con, r) for r in rows.fetchall()]

    @app.get(f"{api}/documents/{{doc_id}}", response_model=DocumentOut, tags=["documents"])
    def document(doc_id: int, con: Db) -> DocumentOut:
        return _doc(con, _get_doc(con, doc_id))

    @app.get(f"{api}/documents/{{doc_id}}/file", tags=["documents"], response_class=FileResponse)
    def document_file(doc_id: int, con: Db) -> FileResponse:
        """The original file, unchanged (for the viewer)."""
        r = _get_doc(con, doc_id)
        path = (settings.data_dir / r["storage_path"]).resolve()
        if settings.documents_dir.resolve() not in path.parents:  # defence in depth: paths come from the hash
            raise HTTPException(500, "stored path outside the documents directory")
        return FileResponse(path, media_type=r["content_type"], content_disposition_type="inline",
                            filename=f"document-{doc_id}{path.suffix}")

    def _latest_task(con: sqlite3.Connection, doc_id: int) -> sqlite3.Row | None:
        return con.execute("SELECT * FROM processing_tasks WHERE document_id = ? ORDER BY id DESC LIMIT 1",
                           (doc_id,)).fetchone()

    @app.post(f"{api}/documents/{{doc_id}}/process", response_model=ActionOut, status_code=202, tags=["documents"])
    def process(doc_id: int, con: Db) -> ActionOut:
        """Queue (re)processing. Each run creates a new extraction; earlier ones are kept."""
        _get_doc(con, doc_id)
        return ActionOut(status="queued", task_id=store.enqueue(con, settings, doc_id))

    @app.post(f"{api}/documents/{{doc_id}}/retry", response_model=ActionOut, status_code=202, tags=["documents"])
    def retry(doc_id: int, con: Db) -> ActionOut:
        r = _get_doc(con, doc_id)
        if r["status"] not in ("failed", "cancelled"):
            raise store.Conflict(f"document {doc_id} is {r['status']}; only failed or cancelled documents are retried")
        return ActionOut(status="queued", task_id=store.enqueue(con, settings, doc_id))

    @app.post(f"{api}/documents/{{doc_id}}/cancel", response_model=ActionOut, tags=["documents"])
    def cancel(doc_id: int, con: Db) -> ActionOut:
        _get_doc(con, doc_id)
        t = _latest_task(con, doc_id)
        if t is None or t["status"] not in ("queued", "running"):
            raise store.Conflict(f"document {doc_id} has no queued or running task")
        return ActionOut(status=store.request_cancel(con, t["id"]), task_id=t["id"])

    def _issues(con: sqlite3.Connection, eid: int) -> list[IssueOut]:
        return [IssueOut(seq=i["seq"], code=i["code"], severity=i["severity"], blocking=bool(i["blocking"]),
                         message=i["message"], field=i["field"], line_no=i["line_no"],
                         evidence=json.loads(i["evidence_json"]), recommended_action=i["recommended_action"])
                for i in con.execute("SELECT * FROM validation_issues WHERE extraction_id = ? ORDER BY seq", (eid,))]

    def _current_extraction(con: sqlite3.Connection, doc_id: int) -> sqlite3.Row:
        r = _get_doc(con, doc_id)
        if not r["current_extraction_id"]:
            raise store.NotFound(f"document {doc_id} has no extraction yet (status {r['status']})")
        return con.execute("SELECT * FROM extractions WHERE id = ?", (r["current_extraction_id"],)).fetchone()

    @app.get(f"{api}/documents/{{doc_id}}/order", response_model=OrderOut, tags=["documents"])
    def order(doc_id: int, con: Db, extraction_id: int | None = None) -> OrderOut:
        """Header, lines (every cell with raw/normalized value and provenance), issues, page metadata, the
        reconciliation summary and the decision. ``extraction_id`` shows an earlier revision."""
        doc = _get_doc(con, doc_id)
        if extraction_id is None:
            e = _current_extraction(con, doc_id)
        else:
            e = con.execute("SELECT * FROM extractions WHERE id = ? AND document_id = ?",
                            (extraction_id, doc_id)).fetchone()
            if e is None:
                raise store.NotFound(f"extraction {extraction_id} of document {doc_id}")
        lines = [LineOut(line_no=x["line_no"], key=x["line_key"], source_row=x["source_row"],
                         product_group_id=x["product_group_id"],
                         sku_key=x["sku_key"], ordered_quantity=x["ordered_quantity"], ordered_uom=x["ordered_uom"],
                         base_quantity=x["base_quantity"], base_uom=x["base_uom"], cells=json.loads(x["cells_json"]),
                         conversion=json.loads(x["conversion_json"]) if x["conversion_json"] else None)
                 for x in con.execute("SELECT * FROM order_lines WHERE extraction_id = ? ORDER BY line_no", (e["id"],))]
        pages = [PageOut(page_no=p["page_no"], width=p["width"], height=p["height"], rotation=p["rotation"],
                         word_count=p["word_count"], text_layer=p["text_layer"],
                         text_layer_reasons=json.loads(p["text_layer_reasons_json"]), ocr_words=p["ocr_words"],
                         deskew_degrees=p["deskew_degrees"])
                 for p in con.execute("SELECT * FROM document_pages WHERE extraction_id = ? ORDER BY page_no",
                                      (e["id"],))]
        return OrderOut(document_id=doc_id, extraction_id=e["id"], created_at=e["created_at"],
                        core_version=e["core_version"], parser=e["parser"], test_mode=bool(e["test_mode"]),
                        seconds=e["seconds"], header=json.loads(e["header_json"]),
                        product_groups=json.loads(e["product_groups_json"]), comments=json.loads(e["comments_json"]),
                        lines=lines, issues=_issues(con, e["id"]), pages=pages, kind=e["kind"],
                        parent_extraction_id=e["parent_extraction_id"], root_extraction_id=e["root_extraction_id"],
                        is_current=e["id"] == doc["current_extraction_id"], correctable=_correctable(con, e),
                        profile_id=e["profile_id"], master_version_id=e["master_version_id"],
                        reconciliation=[ReconOut(**r) for r in json.loads(e["reconciliation_json"] or "[]")],
                        decision=_decision(con, doc["decision_id"]))

    def _correctable(con: sqlite3.Connection, e: sqlite3.Row) -> bool:
        if e["root_extraction_id"] is None:
            return False
        r = con.execute("SELECT raw_json IS NOT NULL FROM extractions WHERE id = ?",
                        (e["root_extraction_id"],)).fetchone()
        return bool(r and r[0])

    def _decision(con: sqlite3.Connection, did: int | None) -> DecisionOut | None:
        if did is None:
            return None
        r = con.execute("SELECT * FROM decisions WHERE id = ?", (did,)).fetchone()
        return DecisionOut(id=r["id"], decision=r["decision"], extraction_id=r["extraction_id"], actor=r["actor"],
                           at=r["at"], reason=r["reason"], overridden_issues=json.loads(r["overridden_issues_json"]),
                           snapshot=json.loads(r["snapshot_json"]) if r["snapshot_json"] else None)

    @app.get(f"{api}/documents/{{doc_id}}/revisions", response_model=list[RevisionOut], tags=["review"])
    def revisions(doc_id: int, con: Db) -> list[RevisionOut]:
        """Every extraction of the document, newest first: processing runs and review revisions."""
        doc = _get_doc(con, doc_id)
        return [RevisionOut(id=e["id"], kind=e["kind"], parent_extraction_id=e["parent_extraction_id"],
                            root_extraction_id=e["root_extraction_id"], created_at=e["created_at"],
                            line_count=e["line_count"], issue_count=e["issue_count"],
                            blocking_count=e["blocking_count"], is_current=e["id"] == doc["current_extraction_id"],
                            correctable=_correctable(con, e))
                for e in con.execute("SELECT * FROM extractions WHERE document_id = ? ORDER BY id DESC",
                                     (doc_id,)).fetchall()]

    @app.get(f"{api}/documents/{{doc_id}}/corrections", response_model=list[CorrectionOut], tags=["review"])
    def corrections(doc_id: int, con: Db) -> list[CorrectionOut]:
        _get_doc(con, doc_id)
        return [CorrectionOut(**{k: r[k] for k in CorrectionOut.model_fields if k != "old_value"},
                              old_value=json.loads(r["old_value_json"]) if r["old_value_json"] else None)
                for r in con.execute("SELECT * FROM corrections WHERE document_id = ? ORDER BY id DESC",
                                     (doc_id,)).fetchall()]

    @app.post(f"{api}/documents/{{doc_id}}/corrections", response_model=OrderOut, tags=["review"])
    def correct(doc_id: int, body: CorrectionsIn, con: Db) -> OrderOut:
        """Record a batch of corrections and return the rebuilt order (a new revision). Converted and derived
        values cannot be edited (§12.8): they recompute. Bulk "apply to all matching rows" is one batch."""
        changes = [review_store.Change(op=c.op, line=c.line, field=c.field, value=c.value, after=c.after,
                                       cells=c.cells) for c in body.changes]
        review_store.apply_corrections(con, settings, doc_id, body.revision, changes, body.reason)
        return order(doc_id, con)

    @app.post(f"{api}/documents/{{doc_id}}/approve", response_model=OrderOut, tags=["review"])
    def approve(doc_id: int, body: DecisionIn, con: Db) -> OrderOut:
        """§16.6: refused in test mode and while blocking issues are open, unless overriding is switched on
        (``PO_ALLOW_BLOCKING_OVERRIDE``) and a reason is given. Stores the conversion snapshot (§12.6)."""
        review_store.approve(con, settings, doc_id, body.revision, body.reason)
        return order(doc_id, con)

    @app.post(f"{api}/documents/{{doc_id}}/reject", response_model=OrderOut, tags=["review"])
    def reject(doc_id: int, body: DecisionIn, con: Db) -> OrderOut:
        review_store.reject(con, doc_id, body.revision, body.reason)
        return order(doc_id, con)

    @app.get(f"{api}/documents/{{doc_id}}/issues", response_model=list[IssueOut], tags=["documents"])
    def issues(doc_id: int, con: Db) -> list[IssueOut]:
        return _issues(con, _current_extraction(con, doc_id)["id"])

    # -- learning loop and regression (§17, §16.4, §8.1, §23) --------------------------------------------------

    CORPUS_SQL = ("SELECT r.*, c.code AS customer_code, d.original_name FROM regression_corpus r "
                  "JOIN customers c ON c.id = r.customer_id JOIN documents d ON d.id = r.document_id")

    def _corpus(r: sqlite3.Row) -> CorpusEntryOut:
        t = json.loads(r["truth_json"])
        return CorpusEntryOut(id=r["id"], customer_code=r["customer_code"], document_id=r["document_id"],
                              original_name=r["original_name"], truth_status=r["truth_status"], source=r["source"],
                              status=r["status"], note=r["note"], header_fields=len(t.get("header", {})),
                              lines=len(t.get("lines", [])), added_by=r["added_by"], added_at=r["added_at"],
                              retired_by=r["retired_by"], retired_at=r["retired_at"])

    @app.get(f"{api}/customers/{{code}}/corpus", response_model=list[CorpusEntryOut], tags=["regression"])
    def corpus(code: str, con: Db, include_retired: bool = False) -> list[CorpusEntryOut]:
        sql = CORPUS_SQL + " WHERE c.code = ?" + ("" if include_retired else " AND r.status = 'active'")
        return [_corpus(r) for r in con.execute(sql + " ORDER BY r.id", (code,))]

    @app.post(f"{api}/customers/{{code}}/corpus", response_model=CorpusEntryOut, status_code=201,
              tags=["regression"])
    def add_corpus(code: str, body: CorpusIn, con: Db) -> CorpusEntryOut:
        """Add a document to the customer's regression corpus (§23.1): an approved order is its own ground truth;
        any other document needs a truth file (``truth``, the corpus truth format)."""
        eid = learning_store.add_corpus_entry(con, code, body.document_id, body.truth, body.note)
        return _corpus(con.execute(CORPUS_SQL + " WHERE r.id = ?", (eid,)).fetchone())

    @app.get(f"{api}/corpus/{{eid}}/truth", tags=["regression"])
    def corpus_truth(eid: int, con: Db) -> dict[str, Any]:
        r = con.execute("SELECT truth_json FROM regression_corpus WHERE id = ?", (eid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"corpus entry {eid} not found")
        return json.loads(r["truth_json"])

    @app.post(f"{api}/corpus/{{eid}}/retire", response_model=CorpusEntryOut, tags=["regression"])
    def retire_corpus(eid: int, body: ReasonIn, con: Db) -> CorpusEntryOut:
        learning_store.retire_corpus_entry(con, eid, body.reason)
        return _corpus(con.execute(CORPUS_SQL + " WHERE r.id = ?", (eid,)).fetchone())

    RUN_SQL = ("SELECT x.*, p.version AS profile_version, p.sha256 AS current_sha, b.version AS baseline_version "
               "FROM regression_runs x JOIN customer_profiles p ON p.id = x.profile_id "
               "LEFT JOIN customer_profiles b ON b.id = x.baseline_profile_id")

    def _run(con: sqlite3.Connection, r: sqlite3.Row, detail: bool = False) -> RunOut:
        _, fp = learning_store.active_corpus(con, r["customer_id"])
        f = dict(id=r["id"], profile_id=r["profile_id"], profile_version=r["profile_version"],
                 profile_sha256=r["profile_sha256"], content_current=r["profile_sha256"] == r["current_sha"],
                 baseline_profile_id=r["baseline_profile_id"], baseline_version=r["baseline_version"],
                 master_version_id=r["master_version_id"], corpus_entries=len(json.loads(r["corpus_json"])),
                 corpus_current=r["corpus_fingerprint"] == fp, status=r["status"], requested_by=r["requested_by"],
                 requested_at=r["requested_at"], started_at=r["started_at"], finished_at=r["finished_at"],
                 error=r["error"], summary=json.loads(r["summary_json"]) if r["summary_json"] else None)
        if not detail:
            return RunOut(**f)
        ex = [ExplanationOut(item_key=e["item_key"], reason=e["reason"], actor=e["actor"], at=e["at"])
              for e in con.execute("SELECT * FROM regression_explanations WHERE run_id = ? ORDER BY id", (r["id"],))]
        return RunDetail(**f, results=json.loads(r["results_json"] or "[]"), explanations=ex)

    def _get_run(con: sqlite3.Connection, rid: int) -> sqlite3.Row:
        r = con.execute(RUN_SQL + " WHERE x.id = ?", (rid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"regression run {rid} not found")
        return r

    @app.get(f"{api}/profiles/{{pid}}/regression-runs", response_model=list[RunOut], tags=["regression"])
    def profile_runs(pid: int, con: Db) -> list[RunOut]:
        return [_run(con, r) for r in con.execute(RUN_SQL + " WHERE x.profile_id = ? ORDER BY x.id DESC", (pid,))]

    @app.get(f"{api}/regression-runs/{{rid}}", response_model=RunDetail, tags=["regression"])
    def regression_run(rid: int, con: Db) -> RunOut:
        return _run(con, _get_run(con, rid), detail=True)

    @app.post(f"{api}/regression-runs/{{rid}}/explain", response_model=RunDetail, tags=["regression"])
    def explain_regression(rid: int, body: ExplainIn, con: Db) -> RunOut:
        """Record why a regression is acceptable (e.g. the truth was wrong, or the change is intended)."""
        learning_store.explain(con, rid, body.key, body.reason)
        return _run(con, _get_run(con, rid), detail=True)

    @app.get(f"{api}/profiles/{{pid}}/gate", response_model=GateOut, tags=["regression"])
    def approval_gate(pid: int, con: Db) -> GateOut:
        """Whether the §8.1 regression gate would let this version be approved now."""
        try:
            d = learning_store.gate(con, profile_store.get(con, pid))
        except store.Conflict as e:
            return GateOut(ok=False, detail=str(e))
        if "regression_run" in d:
            return GateOut(ok=True, detail=f"regression run {d['regression_run']} passed "
                                           f"({d['regressions']} regression(s), all explained)")
        return GateOut(ok=True, detail=d["regression"])

    @app.get(f"{api}/profiles/{{pid}}/diff", response_model=list[DiffOut], tags=["profiles"])
    def profile_diff(pid: int, other: int, con: Db) -> list[DiffOut]:
        """Field-by-field changes from version ``other`` to this one (JSON paths)."""
        from po_core.learning import json_diff

        a, b = profile_store.get(con, other), profile_store.get(con, pid)
        if a["customer_id"] != b["customer_id"]:
            raise HTTPException(409, "the two versions belong to different customers")
        ignore = {"/profileVersion", "/status"}
        return [DiffOut(**d) for d in json_diff(json.loads(a["profile_json"]), json.loads(b["profile_json"]))
                if d["path"] not in ignore]

    SUGG_SQL = ("SELECT s.*, c.code AS customer_code, (SELECT COUNT(*) FROM suggestion_evidence e "
                "WHERE e.suggestion_id = s.id) AS evidence_count FROM rule_suggestions s "
                "JOIN customers c ON c.id = s.customer_id")

    def _sugg(con: sqlite3.Connection, r: sqlite3.Row, detail: bool = False) -> SuggestionOut:
        f = dict(id=r["id"], customer_code=r["customer_code"], kind=r["kind"], target=r["target"], key=r["key"],
                 value=json.loads(r["value_json"]), replaces=json.loads(r["replaces_json"]),
                 description=r["description"], status=r["status"], evidence_count=r["evidence_count"],
                 created_at=r["created_at"], decided_by=r["decided_by"], decided_at=r["decided_at"],
                 decision_reason=r["decision_reason"], result_profile_id=r["result_profile_id"])
        if not detail:
            return SuggestionOut(**f)
        ev = [EvidenceOut(document_id=e["document_id"], original_name=e["original_name"],
                          extraction_id=e["extraction_id"], source=e["source"], detail=json.loads(e["detail_json"]),
                          actor=e["actor"], at=e["at"])
              for e in con.execute("SELECT e.*, d.original_name FROM suggestion_evidence e JOIN documents d "
                                   "ON d.id = e.document_id WHERE e.suggestion_id = ? ORDER BY e.id", (r["id"],))]
        return SuggestionDetail(**f, evidence=ev)

    @app.get(f"{api}/suggestions", response_model=list[SuggestionOut], tags=["learning"])
    def suggestions(con: Db, customer: str | None = None, status: str | None = "open") -> list[SuggestionOut]:
        q, args = SUGG_SQL + " WHERE 1 = 1", []
        if customer:
            q, args = q + " AND c.code = ?", [*args, customer]
        if status:
            q, args = q + " AND s.status = ?", [*args, status]
        return [_sugg(con, r) for r in con.execute(q + " ORDER BY s.id DESC", args)]

    @app.get(f"{api}/suggestions/{{sid}}", response_model=SuggestionDetail, tags=["learning"])
    def suggestion(sid: int, con: Db) -> SuggestionOut:
        r = con.execute(SUGG_SQL + " WHERE s.id = ?", (sid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"suggestion {sid} not found")
        return _sugg(con, r, detail=True)

    @app.post(f"{api}/customers/{{code}}/suggestions/apply", response_model=ProfileDetail, tags=["learning"])
    def apply_suggestions(code: str, body: ApplySuggestionsIn, con: Db) -> ProfileDetail:
        """Approve suggestions: one new **draft** profile version with all of them (§17.5). It still has to be
        tested, regression-run and approved like any version."""
        return _profile_detail(con, learning_store.apply_suggestions(con, code, body.ids, body.note))

    @app.post(f"{api}/suggestions/{{sid}}/reject", response_model=SuggestionDetail, tags=["learning"])
    def reject_suggestion(sid: int, body: ReasonIn, con: Db) -> SuggestionOut:
        learning_store.reject_suggestion(con, sid, body.reason)
        return suggestion(sid, con)

    @app.get(f"{api}/corrections", response_model=list[CorrectionOut], tags=["learning"])
    def all_corrections(con: Db, customer: str | None = None,
                        limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> list[CorrectionOut]:
        """Correction history across documents (§17.1-17.2), newest first."""
        q = ("SELECT k.* FROM corrections k JOIN documents d ON d.id = k.document_id JOIN customers c "
             "ON c.id = d.customer_id")
        args: list[Any] = []
        if customer:
            q, args = q + " WHERE c.code = ?", [customer]
        return [CorrectionOut(**{k: r[k] for k in CorrectionOut.model_fields if k not in ("old_value", "document_id")},
                              document_id=r["document_id"],
                              old_value=json.loads(r["old_value_json"]) if r["old_value_json"] else None)
                for r in con.execute(q + " ORDER BY k.id DESC LIMIT ?", (*args, limit))]

    @app.post(f"{api}/documents/{{doc_id}}/teach", tags=["review"])
    def teach(doc_id: int, body: TeachIn, con: Db) -> dict[str, Any]:
        """Teach by clicking (§16.4): the text in the box becomes the field's value on this order (a recorded
        correction) and a profile suggestion (label alias or page region). The profile is not changed."""
        box = {"page": body.page, "x0": body.x0, "top": body.top, "x1": body.x1, "bottom": body.bottom}
        rev, sid = learning_store.teach(con, settings, doc_id, body.revision, body.field, box, body.value,
                                        body.reason)
        return {"revision": rev, "suggestion": suggestion(sid, con).model_dump()}

    # -- local LLM assistance (§10.2, §8.4, §15; ADR-011) --------------------------------------------------------

    def _job(con: sqlite3.Connection, r: sqlite3.Row) -> LlmJobOut:
        applied = [{"revision": a["result_extraction_id"], "header": bool(a["applied_header"]),
                    "lines": bool(a["applied_lines"]), "actor": a["actor"], "at": a["at"], "reason": a["reason"]}
                   for a in con.execute("SELECT * FROM llm_applications WHERE job_id = ? ORDER BY id", (r["id"],))]
        return LlmJobOut(id=r["id"], kind=r["kind"], customer=r["customer_code"], document_id=r["document_id"],
                         extraction_id=r["extraction_id"], input=json.loads(r["input_json"]), status=r["status"],
                         model=r["model"], requested_by=r["requested_by"], requested_at=r["requested_at"],
                         started_at=r["started_at"], finished_at=r["finished_at"], seconds=r["seconds"],
                         output=json.loads(r["output_json"]) if r["output_json"] else None, error=r["error"],
                         result_profile_id=r["result_profile_id"], applied=applied)

    @app.get(f"{api}/llm-jobs", response_model=list[LlmJobOut], tags=["llm"])
    def llm_jobs(con: Db, document_id: int | None = None, customer: str | None = None,
                 kind: Literal["fallback", "bootstrap", "explain"] | None = None,
                 limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[LlmJobOut]:
        q, args = ("SELECT j.*, c.code AS customer_code FROM llm_jobs j JOIN customers c ON c.id = j.customer_id "
                   "WHERE 1=1"), []
        for col, v in (("j.document_id", document_id), ("c.code", customer), ("j.kind", kind)):
            if v is not None:
                q += f" AND {col} = ?"
                args.append(v)
        return [_job(con, r) for r in con.execute(q + " ORDER BY j.id DESC LIMIT ?", (*args, limit))]

    @app.get(f"{api}/llm-jobs/{{jid}}", response_model=LlmJobOut, tags=["llm"])
    def llm_job(jid: int, con: Db) -> LlmJobOut:
        return _job(con, llm_store.get_job(con, jid))

    @app.post(f"{api}/documents/{{doc_id}}/llm-proposal", response_model=LlmJobOut, status_code=202, tags=["llm"])
    def llm_proposal(doc_id: int, body: ProposalIn, con: Db) -> LlmJobOut:
        """Ask the local model to read one page (§10.2). The worker checks every value against the page's words
        and reconciles the lines with the printed total / line count. Nothing changes until a reviewer applies it."""
        return llm_job(llm_store.request_fallback(con, settings, doc_id, body.revision, body.page), con)

    @app.post(f"{api}/llm-jobs/{{jid}}/apply", response_model=OrderOut, tags=["llm"])
    def llm_apply(jid: int, body: ApplyProposalIn, con: Db) -> OrderOut:
        """Apply a proposal as LLM-sourced corrections: header values, and/or the lines (replacing the lines read on
        that page). Every value is flagged; disagreements block approval until acknowledged with a reason."""
        job = llm_store.get_job(con, jid)
        llm_store.apply_proposal(con, settings, jid, body.revision, header=body.header, lines=body.lines,
                                 reason=body.reason)
        return order(job["document_id"], con)

    @app.post(f"{api}/documents/{{doc_id}}/explain-issue", response_model=LlmJobOut, status_code=202, tags=["llm"])
    def llm_explain(doc_id: int, body: ExplainIssueIn, con: Db) -> LlmJobOut:
        """A plain-language explanation of one issue, from the issue and its cells only. Labelled as LLM output."""
        return llm_job(llm_store.request_explain(con, settings, doc_id, body.revision, body.seq), con)

    def _sample(r: sqlite3.Row) -> SampleOut:
        return SampleOut(**{k: r[k] for k in SampleOut.model_fields})

    @app.get(f"{api}/customers/{{code}}/bootstrap-samples", response_model=list[SampleOut], tags=["llm"])
    def samples(code: str, con: Db) -> list[SampleOut]:
        c = learning_store._customer(con, code)
        return [_sample(r) for r in con.execute("SELECT * FROM bootstrap_samples WHERE customer_id = ? ORDER BY id",
                                                (c["id"],))]

    @app.post(f"{api}/customers/{{code}}/bootstrap-samples", response_model=SampleOut, status_code=201,
              tags=["llm"], openapi_extra={"requestBody": {"required": True, "content": {
                  "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
    async def add_sample(code: str, request: Request, con: Db,
                         filename: Annotated[str, Query(min_length=1, max_length=255)]) -> SampleOut:
        """Upload one sample PO (raw body) for bootstrapping a profile (§8.4). Stored, not processed."""
        from po_core.documents import IntakeError

        learning_store._customer(con, code)
        limit = settings.max_upload_bytes
        tmp = settings.tmp_dir / f"sample-{uuid.uuid4().hex}"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        try:
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, f"file is larger than the limit of {limit} bytes")
                    f.write(chunk)
            name = Path(filename.replace("\\", "/")).name or "sample"
            try:
                sid = llm_store.add_sample(con, settings, code, tmp, name)
            except IntakeError as e:
                raise HTTPException(400, str(e)) from None
        finally:
            tmp.unlink(missing_ok=True)
        return _sample(con.execute("SELECT * FROM bootstrap_samples WHERE id = ?", (sid,)).fetchone())

    @app.post(f"{api}/customers/{{code}}/bootstrap", response_model=LlmJobOut, status_code=202, tags=["llm"])
    def llm_bootstrap(code: str, body: BootstrapIn, con: Db) -> LlmJobOut:
        """Draft a profile from 2–5 samples (§8.4). The result is a new *draft* version with every assumption in its
        notes; it must be tested, regression-run and approved like any other version."""
        return llm_job(llm_store.request_bootstrap(con, settings, code, body.sample_ids), con)

    # -- export (§18) ------------------------------------------------------------------------------------------

    def _template(r: sqlite3.Row, detail: bool = False) -> TemplateOut:
        t = json.loads(r["template_json"])
        f = dict(id=r["id"], name=r["name"], version=r["version"], status=r["status"], format=r["format"],
                 description=t.get("description", ""), sha256=r["sha256"], source=r["source"],
                 created_by=r["created_by"], created_at=r["created_at"])
        return TemplateDetail(**f, template=t) if detail else TemplateOut(**f)

    @app.get(f"{api}/export-templates", response_model=list[TemplateOut], tags=["export"])
    def export_templates(con: Db, include_retired: bool = False) -> list[TemplateOut]:
        sql = "SELECT * FROM export_templates" + ("" if include_retired else " WHERE status = 'active'")
        return [_template(r) for r in con.execute(sql + " ORDER BY name, version DESC")]

    @app.get(f"{api}/export-templates/schema", tags=["export"])
    def export_template_schema() -> dict[str, Any]:
        from po_core.export import template_json_schema

        return template_json_schema()

    @app.post(f"{api}/export-templates/validate", response_model=ValidationOut, tags=["export"])
    def validate_export_template(body: dict[str, Any]) -> ValidationOut:
        from po_core.export import template_problems

        probs = template_problems(body)
        return ValidationOut(valid=not probs, problems=[Problem(**p) for p in probs])

    @app.post(f"{api}/export-templates", response_model=TemplateDetail, status_code=201, tags=["export"])
    def create_export_template(body: dict[str, Any], con: Db) -> TemplateOut:
        """Store as the next version of its name (earlier versions are retired). Content is immutable."""
        tid = export_store.create_template(con, body, source="api")
        return _template(export_store.get_template(con, tid), detail=True)

    @app.get(f"{api}/export-templates/{{tid}}", response_model=TemplateDetail, tags=["export"])
    def export_template(tid: int, con: Db) -> TemplateOut:
        return _template(export_store.get_template(con, tid), detail=True)

    @app.post(f"{api}/export-templates/{{tid}}/retire", response_model=TemplateDetail, tags=["export"])
    def retire_export_template(tid: int, con: Db) -> TemplateOut:
        export_store.retire_template(con, tid)
        return _template(export_store.get_template(con, tid), detail=True)

    @app.get(f"{api}/exports/candidates", response_model=list[CandidateOut], tags=["export"])
    def export_candidates(con: Db, customer: str | None = None,
                          approved_from: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
                          approved_to: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
                          ) -> list[CandidateOut]:
        """Approved orders (not test mode) that an export with this filter would include."""
        out = []
        for r in export_store.candidates(con, customer, approved_from, approved_to):
            po = json.loads(r["header_json"]).get("cells", {}).get("poNumber") or {}
            out.append(CandidateOut(document_id=r["id"], original_name=r["original_name"],
                                    customer_code=r["customer_code"], po_number=po.get("value"),
                                    approved_at=r["approved_at"], approver=r["approver"], line_count=r["line_count"]))
        return out

    EXPORT_SQL = ("SELECT x.*, t.name AS template_name, t.version AS template_version, t.format "
                  "FROM exports x JOIN export_templates t ON t.id = x.template_id")

    def _export(r: sqlite3.Row) -> ExportOut:
        return ExportOut(id=r["id"], template_id=r["template_id"], template_name=r["template_name"],
                         template_version=r["template_version"], format=r["format"],
                         include_unapproved=bool(r["include_unapproved"]), reason=r["reason"],
                         filter=json.loads(r["filter_json"]), document_ids=json.loads(r["document_ids_json"]),
                         extraction_ids=json.loads(r["extraction_ids_json"]), row_count=r["row_count"],
                         file_name=r["file_name"], sha256=r["sha256"], size_bytes=r["size_bytes"], actor=r["actor"],
                         at=r["at"])

    def _get_export(con: sqlite3.Connection, xid: int) -> sqlite3.Row:
        r = con.execute(f"{EXPORT_SQL} WHERE x.id = ?", (xid,)).fetchone()
        if r is None:
            raise HTTPException(404, f"export {xid} not found")
        return r

    @app.post(f"{api}/exports", response_model=ExportOut, status_code=201, tags=["export"])
    def create_export(body: ExportIn, con: Db) -> ExportOut:
        """Approved orders only, unless ``include_unapproved`` (explicit documents + reason; file is watermarked).
        Fails with 422 and every problem when any line cannot be expressed by the template; nothing is written."""
        filt = {k: v for k, v in (("customer", body.customer), ("approved_from", body.approved_from),
                                  ("approved_to", body.approved_to)) if v}
        xid = export_store.create_export(con, settings, template_id=body.template_id, document_ids=body.document_ids,
                                         filter_=filt, include_unapproved=body.include_unapproved, reason=body.reason)
        return _export(_get_export(con, xid))

    @app.get(f"{api}/exports", response_model=list[ExportOut], tags=["export"])
    def exports(con: Db, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[ExportOut]:
        return [_export(r) for r in con.execute(f"{EXPORT_SQL} ORDER BY x.id DESC LIMIT ?", (limit,))]

    @app.get(f"{api}/exports/{{xid}}", response_model=ExportOut, tags=["export"])
    def export_(xid: int, con: Db) -> ExportOut:
        return _export(_get_export(con, xid))

    @app.get(f"{api}/exports/{{xid}}/file", tags=["export"], response_class=FileResponse)
    def export_file(xid: int, con: Db) -> FileResponse:
        from po_core.export import MEDIA_TYPES

        r = _get_export(con, xid)
        path = (settings.data_dir / r["storage_path"]).resolve()
        if settings.exports_dir.resolve() not in path.parents:
            raise HTTPException(500, "stored path outside the exports directory")
        return FileResponse(path, media_type=MEDIA_TYPES[r["format"]], filename=r["file_name"])

    # -- tasks -----------------------------------------------------------------------------------------------

    def _task(r: sqlite3.Row) -> TaskOut:
        return TaskOut(id=r["id"], document_id=r["document_id"], kind=r["kind"], status=r["status"],
                       attempts=r["attempts"], max_attempts=r["max_attempts"],
                       cancel_requested=bool(r["cancel_requested"]), created_at=r["created_at"],
                       started_at=r["started_at"], finished_at=r["finished_at"], error=r["error"])

    @app.get(f"{api}/tasks", response_model=list[TaskOut], tags=["tasks"])
    def tasks(con: Db, status: str | None = None, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[TaskOut]:
        q, args = "SELECT * FROM processing_tasks", []
        if status:
            q, args = q + " WHERE status = ?", [status]
        return [_task(r) for r in con.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit))]

    @app.get(f"{api}/tasks/{{task_id}}", response_model=TaskOut, tags=["tasks"])
    def task(task_id: int, con: Db) -> TaskOut:
        r = con.execute("SELECT * FROM processing_tasks WHERE id = ?", (task_id,)).fetchone()
        if r is None:
            raise store.NotFound(f"task {task_id}")
        return _task(r)

    @app.post(f"{api}/tasks/{{task_id}}/cancel", response_model=ActionOut, tags=["tasks"])
    def task_cancel(task_id: int, con: Db) -> ActionOut:
        return ActionOut(status=store.request_cancel(con, task_id), task_id=task_id)

    # -- web app (built by `npm run build` in web/) ----------------------------------------------------------

    if settings.web_dist.is_dir():
        app.mount("/", StaticFiles(directory=settings.web_dist, html=True), name="web")

    return app
