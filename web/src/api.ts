// Typed client for the local API (/api/v1, see docs/api/openapi.json).
// Every state-changing request carries X-PO-Client: the server refuses it otherwise (CSRF guard).

const BASE = "/api/v1";
const CLIENT = { "X-PO-Client": "1" };

export interface Profile {
  id: number;
  customer_code: string;
  version: number;
  status: string;
  is_active: boolean;
  sha256: string;
  source: string | null;
  imported_at: string;
  created_by: string | null;
  updated_at: string | null;
  approved_by: string | null;
  approved_at: string | null;
  retired_at: string | null;
  based_on_id: number | null;
  note: string | null;
}

export type ProfileJson = Record<string, unknown>;

export interface ProfileDetail extends Profile {
  profile: ProfileJson;
}

export interface Customer {
  id: number;
  code: string;
  name: string | null;
  latest_profile: Profile | null;
  active_profile: Profile | null;
}

export type ProfileAction = "start-testing" | "submit-approval" | "withdraw" | "approve" | "retire" | "rollback";

export interface Problem {
  path: string;
  message: string;
}

export interface AuditEvent {
  id: number;
  at: string;
  actor: string;
  action: string;
  entity: string;
  entity_id: number | null;
  detail: Record<string, unknown>;
}

export interface MasterVersion {
  id: number;
  status: string;
  source_name: string;
  sha256: string;
  created_by: string;
  created_at: string;
  activated_by: string | null;
  activated_at: string | null;
  retired_at: string | null;
  counts: Record<string, number>;
  error_count: number;
  warning_count: number;
}

export interface MasterProblem {
  level: string;
  code: string;
  message: string;
  sheet: string | null;
  row: number | null;
  column: string | null;
}

export interface MasterVersionDetail extends MasterVersion {
  problems: MasterProblem[];
}

export type MasterTable = "uoms" | "products" | "variants" | "pack-levels";

export interface PackOverride {
  id: number;
  customer_code: string;
  item: string;
  from_uom: string;
  to_uom: string;
  factor: string;
  level_version: number;
  effective_from: string | null;
  status: string;
  reason: string | null;
  created_by: string;
  created_at: string;
  approved_by: string | null;
  approved_at: string | null;
  retired_at: string | null;
}

export interface OverrideIn {
  item: string;
  from_uom: string;
  to_uom: string;
  factor: string;
  effective_from?: string | null;
  reason?: string | null;
}

export interface DocumentSummary {
  id: number;
  original_name: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  customer_code: string;
  profile_version: number;
  profile_status: string;
  test_mode: boolean;
  status: string;
  uploaded_by: string;
  uploaded_at: string;
  updated_at: string;
  error: string | null;
  current_extraction_id: number | null;
  line_count: number | null;
  blocking_count: number | null;
  duplicate_of: number[];
}

export interface Provenance {
  method: string;
  page: number | null;
  bbox: { x0: number; top: number; x1: number; bottom: number } | null;
  table_row?: number | null;
  column?: string | null;
}

export interface EditInfo {
  original_raw: string | null;
  original_value: unknown;
  editor: string;
  edited_at: string;
  reason: string | null;
  source?: "reviewer" | "llm";
  llm_job_id?: number | null;
}

export interface Cell {
  raw: string | null;
  value: unknown;
  rule: string | null;
  problems: { code: string; detail: string }[];
  provenance: Provenance | null;
  edit?: EditInfo | null;
}

export interface ConversionTrace {
  from_uom: string;
  to_uom: string;
  steps: { from_uom: string; to_uom: string; factor: string; source: string }[];
  result: string;
}

export interface Line {
  line_no: number;
  key: string | null;
  conversion: ConversionTrace | null;
  sku_key: string | null;
  ordered_quantity: string | null;
  ordered_uom: string | null;
  base_quantity: string | null;
  base_uom: string | null;
  cells: Record<string, Cell>;
}

export interface Issue {
  seq: number;
  code: string;
  severity: string;
  blocking: boolean;
  message: string;
  field: string | null;
  line_no: number | null;
  recommended_action: string | null;
}

export interface PageInfo {
  page_no: number;
  word_count: number;
  text_layer: string;
  text_layer_reasons: string[];
  ocr_words: number;
  deskew_degrees: number;
}

export interface Order {
  document_id: number;
  extraction_id: number;
  created_at: string;
  parser: string;
  test_mode: boolean;
  seconds: number;
  header: { cells: Record<string, Cell>; delivery_type: string | null; delivery_term: string | null };
  lines: Line[];
  issues: Issue[];
  pages: PageInfo[];
  kind: string;
  parent_extraction_id: number | null;
  root_extraction_id: number | null;
  is_current: boolean;
  correctable: boolean;
  profile_id: number;
  master_version_id: number | null;
  reconciliation: { check: string; label: string; status: "ok" | "mismatch" | "notEvaluated"; detail: string; lines: number[] }[];
  decision: Decision | null;
}

export interface Decision {
  id: number;
  decision: "approved" | "rejected";
  extraction_id: number;
  actor: string;
  at: string;
  reason: string | null;
  overridden_issues: { code: string; message: string }[];
  snapshot: Record<string, unknown> | null;
}

export interface Revision {
  id: number;
  kind: string;
  parent_extraction_id: number | null;
  root_extraction_id: number | null;
  created_at: string;
  line_count: number;
  issue_count: number;
  blocking_count: number;
  is_current: boolean;
  correctable: boolean;
}

export interface Correction {
  id: number;
  result_extraction_id: number;
  op: string;
  line_key: string | null;
  field: string | null;
  after_key: string | null;
  old_raw: string | null;
  old_value: unknown;
  new_raw: string | null;
  reason: string | null;
  actor: string;
  at: string;
  source?: string;
  llm_job_id?: number | null;
}

export type Change =
  | { op: "setHeader"; field: string; value: string | null }
  | { op: "setLine"; line: string; field: string; value: string | null }
  | { op: "addLine"; after: string | null; cells?: Record<string, string | null> }
  | { op: "deleteLine"; line: string }
  | { op: "ackIssue"; field: string };

export interface ExportTemplate {
  id: number;
  name: string;
  version: number;
  status: string;
  format: string;
  description: string;
  sha256: string;
  source: string | null;
  created_by: string;
  created_at: string;
}

export interface ExportTemplateDetail extends ExportTemplate {
  template: Record<string, unknown>;
}

export interface ExportCandidate {
  document_id: number;
  original_name: string;
  customer_code: string;
  po_number: string | null;
  approved_at: string;
  approver: string;
  line_count: number;
}

export interface ExportRequest {
  template_id: number;
  document_ids?: number[] | null;
  customer?: string | null;
  approved_from?: string | null;
  approved_to?: string | null;
  include_unapproved?: boolean;
  reason?: string | null;
}

export interface ExportRecord {
  id: number;
  template_id: number;
  template_name: string;
  template_version: number;
  format: string;
  include_unapproved: boolean;
  reason: string | null;
  filter: Record<string, string>;
  document_ids: number[];
  extraction_ids: number[];
  row_count: number;
  file_name: string;
  sha256: string;
  size_bytes: number;
  actor: string;
  at: string;
}

export interface ExportProblem {
  document_id: number;
  line_no: number | null;
  column: string | null;
  code: string;
  message: string;
}

/** Error from the API; ``problems`` is set when an export was refused line by line (HTTP 422). */
export class ApiError extends Error {
  problems: ExportProblem[] = [];
}

export interface Suggestion {
  id: number;
  customer_code: string;
  kind: "dictionaryEntry" | "headerAlias" | "headerRegion";
  target: string;
  key: string | null;
  value: unknown;
  replaces: unknown;
  description: string;
  status: "open" | "approved" | "rejected";
  evidence_count: number;
  created_at: string;
  decided_by: string | null;
  decided_at: string | null;
  decision_reason: string | null;
  result_profile_id: number | null;
}

export interface SuggestionDetail extends Suggestion {
  evidence: { document_id: number; original_name: string; extraction_id: number | null; source: string;
    detail: Record<string, unknown>; actor: string; at: string }[];
}

export interface CorpusEntry {
  id: number;
  customer_code: string;
  document_id: number;
  original_name: string;
  truth_status: string;
  source: string;
  status: string;
  note: string | null;
  header_fields: number;
  lines: number;
  added_by: string;
  added_at: string;
  retired_by: string | null;
  retired_at: string | null;
}

export interface RunMetrics {
  header_correct: number; header_scored: number; line_fields_correct: number; line_fields_scored: number;
  lines_all_correct: number; truth_lines: number; extracted_lines: number; missed_lines: number; extra_lines: number;
  silent_errors: number; blocking_issues: number;
}

export interface RunChange {
  key: string;
  kind: "regression" | "improvement";
  truth: string | null;
  before: string | null;
  after: string | null;
  flagged?: boolean;
}

export interface RegressionRun {
  id: number;
  profile_id: number;
  profile_version: number;
  profile_sha256: string;
  content_current: boolean;
  baseline_profile_id: number | null;
  baseline_version: number | null;
  master_version_id: number | null;
  corpus_entries: number;
  corpus_current: boolean;
  status: string;
  requested_by: string;
  requested_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  summary: { documents: number; errors: number; regressions: number; improvements: number;
    candidate: Partial<RunMetrics>; baseline: Partial<RunMetrics> | null } | null;
}

export interface RegressionRunDetail extends RegressionRun {
  results: { entry_id: number; document_id: number; document: string; truth_status: string; error?: string;
    candidate?: RunMetrics; baseline?: RunMetrics | null; changes?: RunChange[]; silent_errors?: string[] }[];
  explanations: { item_key: string; reason: string; actor: string; at: string }[];
}

export interface DiffEntry {
  path: string;
  change: string;
  old: unknown;
  new: unknown;
}

export interface Health {
  status: string;
  worker: string;
  ocr_engine: string;
  queue: Record<string, number>;
  allow_blocking_override: boolean;
  llm_engine: string;
  llm_model: string | null;
}

// Local LLM assistance (ADR-011): proposals, explanations and bootstrapping. The model only proposes.
export interface ProposedValue {
  raw: string;
  page: number | null;
  bbox: { x0: number; top: number; x1: number; bottom: number } | null;
}

export interface Proposal {
  page: number;
  model: string;
  header: Record<string, ProposedValue | null>;
  lines: Record<string, ProposedValue | null>[];
  dropped: { where: string; field: string; value: string; reason?: string }[];
  reconciliation: { check: string; status: string; detail: string }[];
  disagreements: string[];
  truncated: boolean;
}

export interface Explanation {
  explanation: string;
  checks: string[];
  model: string;
  source: "llm";
}

export interface BootstrapResult {
  profile: ProfileJson;
  assumptions: string[];
  rejected: string[];
  problems: Problem[];
  samples: { index: number; lines: number; blocking: string[]; warnings: string[] }[];
  model: string;
}

export interface LlmJob {
  id: number;
  kind: "fallback" | "bootstrap" | "explain";
  customer: string;
  document_id: number | null;
  extraction_id: number | null;
  input: Record<string, unknown>;
  status: "queued" | "running" | "done" | "failed";
  model: string | null;
  requested_by: string;
  requested_at: string;
  started_at: string | null;
  finished_at: string | null;
  seconds: number | null;
  output: unknown;
  error: string | null;
  result_profile_id: number | null;
  applied: { revision: number; header: boolean; lines: boolean; actor: string; at: string; reason: string | null }[];
}

export interface Sample {
  id: number;
  sha256: string;
  original_name: string;
  size_bytes: number;
  uploaded_by: string;
  uploaded_at: string;
}

async function json<T>(r: Response): Promise<T> {
  if (!r.ok) {
    let detail = `${r.status} ${r.statusText}`;
    let problems: ExportProblem[] = [];
    try {
      const body = await r.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      if (Array.isArray(body?.problems)) problems = body.problems;
    } catch {
      /* not JSON */
    }
    const err = new ApiError(detail);
    err.problems = problems;
    throw err;
  }
  return (await r.json()) as T;
}

const get = <T,>(path: string) => fetch(BASE + path).then((r) => json<T>(r));
const post = <T,>(path: string) => fetch(BASE + path, { method: "POST", headers: CLIENT }).then((r) => json<T>(r));
const send = <T,>(method: string, path: string, body: unknown) =>
  fetch(BASE + path, {
    method,
    headers: { ...CLIENT, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then((r) => json<T>(r));
const qs = (o: Record<string, string | number | null | undefined>) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(o)) if (v !== null && v !== undefined && v !== "") q.set(k, String(v));
  return q.toString();
};

export const api = {
  health: () => get<Health>("/health"),
  customers: () => get<Customer[]>("/customers"),
  documents: () => get<DocumentSummary[]>("/documents"),
  document: (id: number) => get<DocumentSummary>(`/documents/${id}`),
  order: (id: number, extractionId?: number | null) =>
    get<Order>(`/documents/${id}/order${extractionId ? `?extraction_id=${extractionId}` : ""}`),
  revisions: (id: number) => get<Revision[]>(`/documents/${id}/revisions`),
  corrections: (id: number) => get<Correction[]>(`/documents/${id}/corrections`),
  correct: (id: number, revision: number, changes: Change[], reason?: string | null) =>
    send<Order>("POST", `/documents/${id}/corrections`, { revision, changes, reason: reason || null }),
  approve: (id: number, revision: number, reason?: string | null) =>
    send<Order>("POST", `/documents/${id}/approve`, { revision, reason: reason || null }),
  reject: (id: number, revision: number, reason: string) =>
    send<Order>("POST", `/documents/${id}/reject`, { revision, reason }),
  process: (id: number) => post<{ status: string }>(`/documents/${id}/process`),
  retry: (id: number) => post<{ status: string }>(`/documents/${id}/retry`),
  cancel: (id: number) => post<{ status: string }>(`/documents/${id}/cancel`),
  fileUrl: (id: number) => `${BASE}/documents/${id}/file`,
  // profiles (§8.1)
  createCustomer: (code: string, name: string | null) => send<Customer>("POST", "/customers", { code, name }),
  profiles: (code: string) => get<Profile[]>(`/customers/${encodeURIComponent(code)}/profiles`),
  profile: (id: number) => get<ProfileDetail>(`/profiles/${id}`),
  profileSchema: () => get<Record<string, unknown>>("/profiles/schema"),
  validateProfile: (p: unknown) => send<{ valid: boolean; problems: Problem[] }>("POST", "/profiles/validate", p),
  newProfileVersion: (code: string, body: { profile?: ProfileJson; based_on_id?: number; note?: string | null }) =>
    send<ProfileDetail>("POST", `/customers/${encodeURIComponent(code)}/profiles`, body),
  saveProfile: (id: number, profile: ProfileJson, expectedSha: string) =>
    send<ProfileDetail>("PUT", `/profiles/${id}`, { profile, expected_sha256: expectedSha }),
  profileAction: (id: number, action: ProfileAction, note?: string | null) =>
    send<ProfileDetail>("POST", `/profiles/${id}/${action}`, { note: note || null }),
  audit: (entity?: string, entityId?: number) =>
    get<AuditEvent[]>(`/audit?${qs({ entity, entity_id: entityId })}`),
  // master data (§12, §14)
  masterVersions: () => get<MasterVersion[]>("/master/versions"),
  masterVersion: (id: number) => get<MasterVersionDetail>(`/master/versions/${id}`),
  activateMaster: (id: number) => post<MasterVersionDetail>(`/master/versions/${id}/activate`),
  masterRows: (id: number, table: MasterTable, q: string, offset = 0) =>
    get<{ total: number; rows: Record<string, unknown>[] }>(`/master/versions/${id}/${table}?${qs({ q, offset, limit: 100 })}`),
  importMaster: (file: File) =>
    fetch(`${BASE}/master/import?${qs({ filename: file.name })}`, {
      method: "POST",
      headers: { ...CLIENT, "Content-Type": "application/octet-stream" },
      body: file,
    }).then((r) => json<MasterVersionDetail>(r)),
  overrides: (customerCode?: string) => get<PackOverride[]>(`/pack-overrides?${qs({ customer_code: customerCode })}`),
  createOverride: (code: string, body: OverrideIn) =>
    send<PackOverride>("POST", `/customers/${encodeURIComponent(code)}/pack-overrides`, body),
  overrideAction: (id: number, action: "approve" | "retire") => post<PackOverride>(`/pack-overrides/${id}/${action}`),
  // learning loop and regression (§17, §16.4, §8.1, §23)
  suggestions: (customer?: string, status: string = "open") =>
    get<Suggestion[]>(`/suggestions?${qs({ customer, status })}`),
  suggestion: (id: number) => get<SuggestionDetail>(`/suggestions/${id}`),
  applySuggestions: (code: string, ids: number[], note?: string | null) =>
    send<ProfileDetail>("POST", `/customers/${encodeURIComponent(code)}/suggestions/apply`, { ids, note: note || null }),
  rejectSuggestion: (id: number, reason: string) => send<SuggestionDetail>("POST", `/suggestions/${id}/reject`, { reason }),
  corpus: (code: string, includeRetired = false) =>
    get<CorpusEntry[]>(`/customers/${encodeURIComponent(code)}/corpus?${qs({ include_retired: includeRetired ? "true" : null })}`),
  addCorpus: (code: string, documentId: number, truth?: unknown, note?: string | null) =>
    send<CorpusEntry>("POST", `/customers/${encodeURIComponent(code)}/corpus`, { document_id: documentId, truth: truth ?? null, note: note || null }),
  retireCorpus: (id: number) => send<CorpusEntry>("POST", `/corpus/${id}/retire`, {}),
  runRegression: (pid: number) => post<RegressionRun>(`/profiles/${pid}/regression-run`),
  profileRuns: (pid: number) => get<RegressionRun[]>(`/profiles/${pid}/regression-runs`),
  regressionRun: (id: number) => get<RegressionRunDetail>(`/regression-runs/${id}`),
  explainRegression: (id: number, key: string, reason: string) =>
    send<RegressionRunDetail>("POST", `/regression-runs/${id}/explain`, { key, reason }),
  gate: (pid: number) => get<{ ok: boolean; detail: string }>(`/profiles/${pid}/gate`),
  profileDiff: (pid: number, other: number) => get<DiffEntry[]>(`/profiles/${pid}/diff?${qs({ other })}`),
  teach: (id: number, revision: number, field: string, box: { page: number; x0: number; top: number; x1: number; bottom: number }, reason?: string | null) =>
    send<{ revision: number | null; suggestion: Suggestion }>("POST", `/documents/${id}/teach`, { revision, field, ...box, reason: reason || null }),
  // local LLM assistance (§10.2, §8.4, §15; ADR-011)
  llmJobs: (f: { document_id?: number; customer?: string; kind?: string }) =>
    get<LlmJob[]>(`/llm-jobs?${qs(f)}`),
  llmJob: (id: number) => get<LlmJob>(`/llm-jobs/${id}`),
  requestProposal: (id: number, revision: number, page: number) =>
    send<LlmJob>("POST", `/documents/${id}/llm-proposal`, { revision, page }),
  applyProposal: (jobId: number, revision: number, header: boolean, lines: boolean, reason: string) =>
    send<Order>("POST", `/llm-jobs/${jobId}/apply`, { revision, header, lines, reason }),
  explainIssue: (id: number, revision: number, seq: number) =>
    send<LlmJob>("POST", `/documents/${id}/explain-issue`, { revision, seq }),
  samples: (code: string) => get<Sample[]>(`/customers/${encodeURIComponent(code)}/bootstrap-samples`),
  addSample: (code: string, file: File) =>
    fetch(`${BASE}/customers/${encodeURIComponent(code)}/bootstrap-samples?${qs({ filename: file.name })}`, {
      method: "POST",
      headers: { ...CLIENT, "Content-Type": "application/octet-stream" },
      body: file,
    }).then((r) => json<Sample>(r)),
  bootstrap: (code: string, sampleIds: number[]) =>
    send<LlmJob>("POST", `/customers/${encodeURIComponent(code)}/bootstrap`, { sample_ids: sampleIds }),
  // export (§18)
  exportTemplates: (includeRetired = false) =>
    get<ExportTemplate[]>(`/export-templates?${qs({ include_retired: includeRetired ? "true" : null })}`),
  exportTemplate: (id: number) => get<ExportTemplateDetail>(`/export-templates/${id}`),
  validateExportTemplate: (t: unknown) =>
    send<{ valid: boolean; problems: Problem[] }>("POST", "/export-templates/validate", t),
  createExportTemplate: (t: unknown) => send<ExportTemplateDetail>("POST", "/export-templates", t),
  retireExportTemplate: (id: number) => post<ExportTemplateDetail>(`/export-templates/${id}/retire`),
  exportCandidates: (f: { customer?: string; approved_from?: string; approved_to?: string }) =>
    get<ExportCandidate[]>(`/exports/candidates?${qs(f)}`),
  createExport: (body: ExportRequest) => send<ExportRecord>("POST", "/exports", body),
  exports: () => get<ExportRecord[]>("/exports"),
  exportFileUrl: (id: number) => `${BASE}/exports/${id}/file`,
  upload: (file: File, customerCode: string, testMode: boolean, profileId?: number | null) => {
    const q = qs({ customer_code: customerCode, filename: file.name, test_mode: String(testMode), profile_id: profileId });
    return fetch(`${BASE}/documents/upload?${q}`, {
      method: "POST",
      headers: { ...CLIENT, "Content-Type": "application/octet-stream" },
      body: file,
    }).then((r) => json<DocumentSummary>(r));
  },
};

export const ACTIVE = new Set(["uploaded", "queued", "processing"]);
