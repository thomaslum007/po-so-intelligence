import { useCallback, useEffect, useState } from "react";
import MasterDataRoutes from "./MasterRoutes";
import Review from "./Review";
import { ACTIVE, api, type Cell, type Customer, type DocumentSummary, type Health, type Order, type Profile } from "./api";

// Phase 1 shell: upload, document list with live status, document detail (header, lines, issues).
// Phase 2: customers/profiles, master data and audit pages (MasterRoutes). Review and approval come in Phase 3.

function useHashRoute(): string {
  const [hash, setHash] = useState(window.location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export default function App() {
  const route = useHashRoute();
  const m = route.match(/^#\/documents\/(\d+)$/);
  const r = route.match(/^#\/documents\/(\d+)\/review(?:\/(.+))?$/);
  const admin = MasterDataRoutes(route);
  const nav = (href: string, label: string, on: boolean) => <a href={href} className={on ? "on" : ""}>{label}</a>;
  const section = route.startsWith("#/customers") || route.startsWith("#/profiles") || route.startsWith("#/regression-runs") ? "profiles"
    : route.startsWith("#/master") ? "master" : route.startsWith("#/audit") ? "audit" : route.startsWith("#/exports") ? "exports" : "documents";
  return (
    <div className={r ? "app wide" : "app"}>
      <header className="top">
        <a href="#/" className="brand">PO/SO Intelligence</a>
        <nav className="nav">
          {nav("#/", "Documents", section === "documents")}
          {nav("#/customers", "Customers & profiles", section === "profiles")}
          {nav("#/master", "Master data", section === "master")}
          {nav("#/exports", "Export", section === "exports")}
          {nav("#/audit", "Audit", section === "audit")}
        </nav>
        <HealthBadge />
      </header>
      <main>{admin ?? (r ? <Review id={Number(r[1])} initialKey={r[2] ? decodeURIComponent(r[2]) : null} /> : m ? <DocumentDetail id={Number(m[1])} /> : <Home />)}</main>
    </div>
  );
}

function HealthBadge() {
  const [h, setH] = useState<Health | null>(null);
  const [err, setErr] = useState(false);
  useEffect(() => {
    const load = () => api.health().then((x) => { setH(x); setErr(false); }).catch(() => setErr(true));
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);
  if (err) return <span className="badge bad">server unreachable</span>;
  if (!h) return null;
  return (
    <span className={`badge ${h.status === "ok" ? "ok" : "bad"}`} title={`OCR engine: ${h.ocr_engine}`}>
      worker {h.worker}
    </span>
  );
}

function Home() {
  const [docs, setDocs] = useState<DocumentSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => api.documents().then(setDocs).catch((e) => setError(String(e.message ?? e))), []);
  useEffect(() => {
    load();
  }, [load]);
  const busy = docs.some((d) => ACTIVE.has(d.status));
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(load, 1000);
    return () => clearInterval(t);
  }, [busy, load]);
  return (
    <>
      <Upload onUploaded={load} />
      <section>
        <h2>Documents</h2>
        {error && <p className="error">{error}</p>}
        {docs.length === 0 ? <p className="muted">No documents yet.</p> : (
          <table>
            <thead>
              <tr><th>#</th><th>File</th><th>Customer</th><th>Status</th><th>Lines</th><th>Blocking</th><th>Uploaded</th></tr>
            </thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.id}>
                  <td>{d.id}</td>
                  <td><a href={d.current_extraction_id ? `#/documents/${d.id}/review` : `#/documents/${d.id}`}>{d.original_name}</a>{d.duplicate_of.length > 0 && <span className="tag warn">duplicate</span>}</td>
                  <td>{d.customer_code} v{d.profile_version}{d.test_mode && <span className="tag">test</span>}</td>
                  <td><Status s={d.status} /></td>
                  <td className="num">{d.line_count ?? ""}</td>
                  <td className="num">{d.blocking_count ?? ""}</td>
                  <td>{new Date(d.uploaded_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

function Upload({ onUploaded }: { onUploaded: () => void }) {
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [customer, setCustomer] = useState("");
  const [testMode, setTestMode] = useState(true);
  const [versions, setVersions] = useState<Profile[]>([]);
  const [profileId, setProfileId] = useState<number | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  useEffect(() => {
    api.customers().then(setCustomers).catch((e) => setMsg(String(e.message ?? e)));
  }, []);
  useEffect(() => {
    setProfileId(null);
    if (customer) api.profiles(customer).then(setVersions).catch(() => setVersions([]));
    else setVersions([]);
  }, [customer]);
  const selected = customers.find((c) => c.code === customer);
  const noProduction = !testMode && !!selected && !selected.active_profile;
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSending(true);
    setMsg(null);
    const errors: string[] = [];
    for (const f of files) {
      try {
        await api.upload(f, customer, testMode, testMode ? profileId : null);
      } catch (err) {
        errors.push(`${f.name}: ${(err as Error).message}`);
      }
    }
    setSending(false);
    setMsg(errors.length ? errors.join("; ") : `${files.length} file(s) uploaded and queued.`);
    setFiles([]);
    (e.target as HTMLFormElement).reset();
    onUploaded();
  };
  return (
    <section>
      <h2>Upload</h2>
      <form onSubmit={submit} className="upload">
        <label>
          Customer
          <select value={customer} onChange={(e) => setCustomer(e.target.value)} required>
            <option value="">select…</option>
            {customers.map((c) => (
              <option key={c.code} value={c.code}>{c.code}{c.name ? ` (${c.name})` : ""}</option>
            ))}
          </select>
        </label>
        <label>
          Files (PDF, PNG, JPEG, TIFF)
          <input type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff"
            onChange={(e) => setFiles(Array.from(e.target.files ?? []))} required />
        </label>
        <label className="check">
          <input type="checkbox" checked={testMode} onChange={(e) => setTestMode(e.target.checked)} />
          Test mode (any profile version that is not retired; results are marked as test)
        </label>
        {testMode && versions.length > 0 && (
          <label>
            Profile version
            <select value={profileId ?? ""} onChange={(e) => setProfileId(e.target.value ? Number(e.target.value) : null)}>
              <option value="">newest (v{versions[0].version})</option>
              {versions.filter((v) => v.status !== "retired").map((v) => (
                <option key={v.id} value={v.id}>v{v.version} ({v.status}{v.is_active ? ", active" : ""})</option>
              ))}
            </select>
          </label>
        )}
        <button type="submit" disabled={sending || !customer || files.length === 0 || noProduction}>
          {sending ? "Uploading…" : "Upload and process"}
        </button>
        {selected && !testMode && (selected.active_profile
          ? <span className="muted">Production: active profile v{selected.active_profile.version}</span>
          : <span className="error">{customer} has no approved profile: upload in test mode or <a href={`#/customers/${encodeURIComponent(customer)}`}>approve one</a>.</span>)}
      </form>
      {msg && <p className="muted">{msg}</p>}
    </section>
  );
}

function Status({ s }: { s: string }) {
  return <span className={`status s-${s}`}>{s.replace("_", " ")}</span>;
}

function show(v: unknown): string {
  if (v === null || v === undefined) return "";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

function CellView({ c }: { c: Cell | undefined }) {
  if (!c) return null;
  const changed = c.raw !== null && show(c.value) !== c.raw;
  const where = c.provenance ? `${c.provenance.method}, page ${c.provenance.page ?? "?"}` : "no evidence";
  return (
    <span title={`raw: ${c.raw ?? ""}\nrule: ${c.rule ?? ""}\n${where}`} className={c.problems.length ? "cell-problem" : ""}>
      {show(c.value)}{changed && <span className="raw"> ({c.raw})</span>}
    </span>
  );
}

const LINE_FIELDS = ["productCode", "colour", "size", "quantity", "uom", "unitPrice", "amount"];

function DocumentDetail({ id }: { id: number }) {
  const [doc, setDoc] = useState<DocumentSummary | null>(null);
  const [order, setOrder] = useState<Order | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    try {
      const d = await api.document(id);
      setDoc(d);
      setOrder(d.current_extraction_id ? await api.order(id) : null);
      setError(null);
    } catch (e) {
      setError(String((e as Error).message ?? e));
    }
  }, [id]);
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    if (!doc || !ACTIVE.has(doc.status)) return;
    const t = setInterval(load, 1000);
    return () => clearInterval(t);
  }, [doc, load]);
  const act = (f: (id: number) => Promise<unknown>) => () => f(id).then(load).catch((e) => setError(String(e.message ?? e)));

  if (!doc) return <p>{error ?? "Loading…"}</p>;
  const extraCols = order ? LINE_FIELDS.filter((f) => order.lines.some((l) => f in l.cells)) : [];
  return (
    <>
      <section>
        <h2>{doc.original_name} <Status s={doc.status} /></h2>
        <p className="muted">
          {doc.customer_code} profile v{doc.profile_version} ({doc.profile_status}){doc.test_mode ? ", test mode" : ""} ·
          uploaded {new Date(doc.uploaded_at).toLocaleString()} by {doc.uploaded_by} · {(doc.size_bytes / 1024).toFixed(0)} KB ·{" "}
          <a href={api.fileUrl(id)} target="_blank" rel="noreferrer">open original</a>
          {doc.current_extraction_id && <> · <a href={`#/documents/${id}/review`}><b>{["pending_review", "exception"].includes(doc.status) ? "Review and approve" : "Review view"}</b></a></>}
          {doc.duplicate_of.length > 0 && <> · same file as document {doc.duplicate_of.join(", ")}</>}
        </p>
        <div className="actions">
          {ACTIVE.has(doc.status) && <button onClick={act(api.cancel)}>Cancel</button>}
          {["failed", "cancelled"].includes(doc.status) && <button onClick={act(api.retry)}>Retry</button>}
          {["pending_review", "exception"].includes(doc.status) && <button onClick={act(api.process)}>Reprocess</button>}
        </div>
        {doc.error && <p className="error">{doc.error}</p>}
        {error && <p className="error">{error}</p>}
      </section>
      {order && (
        <>
          <section>
            <h3>Issues ({order.issues.length}, {order.issues.filter((i) => i.blocking).length} blocking)</h3>
            <table>
              <thead><tr><th>Severity</th><th>Code</th><th>Line</th><th>Field</th><th>Message</th><th>Action</th></tr></thead>
              <tbody>
                {order.issues.map((i) => (
                  <tr key={i.seq} className={i.blocking ? "blocking" : ""}>
                    <td>{i.severity}{i.blocking ? " · blocking" : ""}</td>
                    <td>{i.code}</td><td className="num">{i.line_no ?? ""}</td><td>{i.field ?? ""}</td>
                    <td>{i.message}</td><td className="muted">{i.recommended_action ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          <section>
            <h3>Header</h3>
            <table className="narrow">
              <tbody>
                {Object.entries(order.header.cells).map(([k, c]) => (
                  <tr key={k}><th>{k}</th><td><CellView c={c} /></td></tr>
                ))}
                {order.header.delivery_type && <tr><th>deliveryType</th><td>{order.header.delivery_type}</td></tr>}
                {order.header.delivery_term && <tr><th>deliveryTerm</th><td>{order.header.delivery_term}</td></tr>}
              </tbody>
            </table>
          </section>
          <section>
            <h3>Lines ({order.lines.length})</h3>
            <table>
              <thead>
                <tr><th>#</th><th>SKU</th>{extraCols.map((f) => <th key={f}>{f}</th>)}<th>Ordered</th><th>Base</th></tr>
              </thead>
              <tbody>
                {order.lines.map((l) => (
                  <tr key={l.line_no}>
                    <td className="num">{l.line_no}</td><td>{l.sku_key}</td>
                    {extraCols.map((f) => <td key={f}><CellView c={l.cells[f]} /></td>)}
                    <td className="num">{l.ordered_quantity} {l.ordered_uom}</td>
                    <td className="num">{l.base_quantity} {l.base_uom}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="muted">
              Extraction {order.extraction_id} · {order.parser} · {order.seconds.toFixed(1)} s ·{" "}
              {order.pages.map((p) => `page ${p.page_no}: ${p.word_count} words, text layer ${p.text_layer}${p.ocr_words ? `, ${p.ocr_words} OCR words` : ""}`).join("; ")}
            </p>
          </section>
        </>
      )}
    </>
  );
}
