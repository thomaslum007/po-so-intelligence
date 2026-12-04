// Phase 4: export approved orders to destination templates (§18), the export log, and template versions.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ApiError,
  type Customer,
  type ExportCandidate,
  type ExportProblem,
  type ExportRecord,
  type ExportTemplate,
  type ExportTemplateDetail,
  type Problem,
} from "./api";
import { when } from "./Profiles";

const msg = (e: unknown) => String((e as Error)?.message ?? e);
const kb = (n: number) => (n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`);

export function ExportsPage() {
  const [templates, setTemplates] = useState<ExportTemplate[]>([]);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [log, setLog] = useState<ExportRecord[]>([]);
  const [tid, setTid] = useState<number | null>(null);
  const [customer, setCustomer] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [cands, setCands] = useState<ExportCandidate[]>([]);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [test, setTest] = useState(false);
  const [testIds, setTestIds] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<ExportProblem[]>([]);
  const [done, setDone] = useState<ExportRecord | null>(null);
  const [busy, setBusy] = useState(false);

  const loadLog = useCallback(() => api.exports().then(setLog).catch((e) => setError(msg(e))), []);
  useEffect(() => {
    api.exportTemplates().then((t) => { setTemplates(t); setTid((x) => x ?? t[0]?.id ?? null); }).catch((e) => setError(msg(e)));
    api.customers().then(setCustomers).catch(() => undefined);
    loadLog();
  }, [loadLog]);
  useEffect(() => {
    api.exportCandidates({ customer, approved_from: from, approved_to: to })
      .then((c) => { setCands(c); setPicked(new Set(c.map((x) => x.document_id))); })
      .catch((e) => setError(msg(e)));
  }, [customer, from, to]);

  const extraIds = useMemo(() => testIds.split(/[\s,]+/).filter(Boolean).map(Number).filter((n) => Number.isInteger(n) && n > 0), [testIds]);
  const ids = [...cands.filter((c) => picked.has(c.document_id)).map((c) => c.document_id), ...(test ? extraIds : [])];
  const unique = [...new Set(ids)];

  const run = async () => {
    if (tid === null) return;
    setBusy(true);
    setError(null);
    setProblems([]);
    setDone(null);
    try {
      const x = await api.createExport({
        template_id: tid, document_ids: unique, customer: customer || null, approved_from: from || null,
        approved_to: to || null, include_unapproved: test, reason: test ? reason : null,
      });
      setDone(x);
      loadLog();
    } catch (e) {
      setError(msg(e));
      if (e instanceof ApiError) setProblems(e.problems);
    } finally {
      setBusy(false);
    }
  };

  const tpl = templates.find((t) => t.id === tid);
  return (
    <>
      <section>
        <h2>Export</h2>
        <p className="muted">Approved orders only. Quantities are converted with the master data recorded when each order was approved.
          If any line cannot be expressed by the template, nothing is written and every problem is listed.</p>
        <form className="upload" onSubmit={(e) => { e.preventDefault(); run(); }}>
          <label>Template
            <select value={tid ?? ""} onChange={(e) => setTid(Number(e.target.value))}>
              {templates.map((t) => <option key={t.id} value={t.id}>{t.name} v{t.version} ({t.format})</option>)}
            </select>
          </label>
          <label>Customer
            <select value={customer} onChange={(e) => setCustomer(e.target.value)}>
              <option value="">all</option>
              {customers.map((c) => <option key={c.code} value={c.code}>{c.code}</option>)}
            </select>
          </label>
          <label>Approved from<input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label>to<input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        </form>
        {tpl?.description && <p className="muted">{tpl.description}</p>}
        <table>
          <thead><tr>
            <th><input type="checkbox" aria-label="all" checked={cands.length > 0 && picked.size === cands.length}
              onChange={(e) => setPicked(new Set(e.target.checked ? cands.map((c) => c.document_id) : []))} /></th>
            <th>Document</th><th>Customer</th><th>PO number</th><th>Lines</th><th>Approved</th><th>By</th>
          </tr></thead>
          <tbody>
            {cands.length === 0 && <tr><td colSpan={7} className="muted">No approved orders match.</td></tr>}
            {cands.map((c) => (
              <tr key={c.document_id}>
                <td><input type="checkbox" aria-label={`document ${c.document_id}`} checked={picked.has(c.document_id)} onChange={(e) => {
                  const n = new Set(picked);
                  if (e.target.checked) n.add(c.document_id); else n.delete(c.document_id);
                  setPicked(n);
                }} /></td>
                <td><a href={`#/documents/${c.document_id}/review`}>{c.original_name}</a></td>
                <td>{c.customer_code}</td><td>{c.po_number}</td><td>{c.line_count}</td>
                <td>{when(c.approved_at)}</td><td>{c.approver}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <details className="test-export" open={test}>
          <summary onClick={(e) => { e.preventDefault(); setTest(!test); }}>
            <label><input type="checkbox" checked={test} readOnly /> Test export including unapproved orders</label>
          </summary>
          <p className="warn-text">Test exports are logged with your reason and every row is marked <b>TEST EXPORT - NOT APPROVED</b>. Rejected orders are never exported.</p>
          <label>Document ids (unapproved)<input value={testIds} onChange={(e) => setTestIds(e.target.value)} placeholder="e.g. 12, 15" /></label>
          <label>Reason<input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} placeholder="why a test export is needed" /></label>
        </details>
        <p>
          <button onClick={run} disabled={busy || tid === null || unique.length === 0 || (test && !reason.trim())}>
            {busy ? "Exporting…" : `Export ${unique.length} order(s)${test ? " as TEST" : ""}`}
          </button>
          {done && <> <span className="ok-text">Exported {done.row_count} row(s).</span> <a href={api.exportFileUrl(done.id)}>Download {done.file_name}</a></>}
        </p>
        {error && <p className="error">{error}</p>}
        {problems.length > 0 && (
          <table>
            <thead><tr><th>Document</th><th>Line</th><th>Column</th><th>Problem</th></tr></thead>
            <tbody>
              {problems.map((p, i) => (
                <tr key={i}>
                  <td><a href={`#/documents/${p.document_id}/review`}>{p.document_id}</a></td>
                  <td>{p.line_no}</td><td>{p.column}</td><td><code>{p.code}</code> {p.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <section>
        <h3>Export log</h3>
        <table>
          <thead><tr><th>#</th><th>When</th><th>Template</th><th>Orders</th><th>Rows</th><th>By</th><th>File</th></tr></thead>
          <tbody>
            {log.length === 0 && <tr><td colSpan={7} className="muted">No exports yet.</td></tr>}
            {log.map((x) => (
              <tr key={x.id}>
                <td>{x.id}</td><td>{when(x.at)}</td>
                <td><a href={`#/exports/templates/${x.template_id}`}>{x.template_name} v{x.template_version}</a></td>
                <td title={`documents ${x.document_ids.join(", ")}`}>{x.document_ids.length}</td>
                <td>{x.row_count}</td><td>{x.actor}</td>
                <td>
                  <a href={api.exportFileUrl(x.id)}>{x.file_name}</a> <span className="muted">{kb(x.size_bytes)}</span>
                  {x.include_unapproved && <span className="tag warn" title={x.reason ?? ""}>TEST</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <TemplateList />
    </>
  );
}

function TemplateList() {
  const [list, setList] = useState<ExportTemplate[]>([]);
  const [all, setAll] = useState(false);
  useEffect(() => {
    api.exportTemplates(all).then(setList).catch(() => undefined);
  }, [all]);
  return (
    <section>
      <h3>Templates</h3>
      <label className="muted"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> show retired versions</label>
      <table>
        <thead><tr><th>Name</th><th>Version</th><th>Format</th><th>Status</th><th>Created</th><th>Description</th></tr></thead>
        <tbody>
          {list.map((t) => (
            <tr key={t.id}>
              <td><a href={`#/exports/templates/${t.id}`}>{t.name}</a></td><td>v{t.version}</td><td>{t.format}</td>
              <td><span className={`tag ${t.status === "active" ? "ok" : ""}`}>{t.status}</span></td>
              <td>{when(t.created_at)} <span className="muted">{t.created_by}</span></td>
              <td className="muted">{t.description}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p><a href="#/exports/templates/new">New template…</a></p>
    </section>
  );
}

const BLANK = {
  name: "new-template",
  description: "",
  format: "csv",
  columns: [
    { type: "field", heading: "PO", source: "poNumber" },
    { type: "field", heading: "SKU", source: "skuKey" },
    { type: "quantity", heading: "Qty", uomHeading: "UOM", policy: { kind: "base" } },
  ],
};

/** One template version (read-only: versions are immutable) and an editor for the next version. */
export function TemplatePage({ id }: { id: number | null }) {
  const [t, setT] = useState<ExportTemplateDetail | null>(null);
  const [text, setText] = useState(id === null ? JSON.stringify(BLANK, null, 2) : "");
  const [editing, setEditing] = useState(id === null);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    if (id === null) return;
    api.exportTemplate(id).then((x) => { setT(x); setText(JSON.stringify(x.template, null, 2)); }).catch((e) => setError(msg(e)));
  }, [id]);
  useEffect(load, [load]);

  const parsed = useMemo(() => { try { return JSON.parse(text) as unknown; } catch { return undefined; } }, [text]);
  const seq = useRef(0);
  useEffect(() => {
    if (!editing || parsed === undefined) return;
    const n = ++seq.current;
    const h = setTimeout(() => {
      api.validateExportTemplate(parsed).then((r) => { if (n === seq.current) setProblems(r.problems); }).catch(() => undefined);
    }, 400);
    return () => clearTimeout(h);
  }, [parsed, editing]);

  const save = async () => {
    try {
      const x = await api.createExportTemplate(parsed);
      window.location.hash = `#/exports/templates/${x.id}`;
    } catch (e) {
      setError(msg(e));
    }
  };
  const retire = async () => {
    if (!t || !window.confirm(`Retire ${t.name} v${t.version}? It can no longer be used for exports.`)) return;
    try {
      setT(await api.retireExportTemplate(t.id));
    } catch (e) {
      setError(msg(e));
    }
  };

  if (id !== null && !t) return <section>{error ?? "Loading…"}</section>;
  return (
    <section>
      <p><a href="#/exports">← Export</a></p>
      <h2>{t ? <>{t.name} v{t.version} <span className={`tag ${t.status === "active" ? "ok" : ""}`}>{t.status}</span></> : "New export template"}</h2>
      {t && <p className="muted">{t.format} · created {when(t.created_at)} by {t.created_by}{t.source ? ` · from ${t.source}` : ""} · sha256 {t.sha256.slice(0, 12)}…</p>}
      {error && <p className="error">{error}</p>}
      <p>
        {t && !editing && <button onClick={() => setEditing(true)}>New version from this…</button>}
        {t && t.status === "active" && !editing && <> <button onClick={retire}>Retire</button></>}
        {editing && <>
          <button onClick={save} disabled={parsed === undefined || problems.length > 0}>Save as {t ? `${t.name} v${t.version + 1}` : "new template"}</button>
          {t && <> <button onClick={() => { setEditing(false); setText(JSON.stringify(t.template, null, 2)); setProblems([]); }}>Cancel</button></>}
          <span className="muted"> Saving creates a new version and retires the earlier ones. Columns come from a fixed list of sources (see the schema); nothing is executed.</span>
        </>}
      </p>
      {editing && parsed === undefined && <p className="error">Not valid JSON.</p>}
      {editing && problems.length > 0 && (
        <ul className="problems">{problems.map((p, i) => <li key={i}><code>{p.path || "/"}</code> {p.message}</li>)}</ul>
      )}
      <textarea className="json" value={text} onChange={(e) => setText(e.target.value)} readOnly={!editing} spellCheck={false} />
    </section>
  );
}
