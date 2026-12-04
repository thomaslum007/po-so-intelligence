import { useCallback, useEffect, useState } from "react";
import {
  api,
  type Customer,
  type MasterTable,
  type MasterVersion,
  type MasterVersionDetail,
  type OverrideIn,
  type PackOverride,
} from "./api";
import { AuditList, when } from "./Profiles";

// Step 2.4: master data versions (import → check → activate), browsing, and §12.3 customer pack overrides.

const msg = (e: unknown) => String((e as Error)?.message ?? e);

function VStatus({ s }: { s: string }) {
  return <span className={`status m-${s}`}>{s}</span>;
}

export function MasterPage() {
  const [versions, setVersions] = useState<MasterVersion[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api.masterVersions().then(setVersions).catch((e) => setError(msg(e))), []);
  useEffect(() => {
    load();
  }, [load]);
  const upload = async (f: File | undefined) => {
    if (!f) return;
    setBusy(true);
    setError(null);
    try {
      const v = await api.importMaster(f);
      setInfo(v.status === "draft"
        ? `Imported as version ${v.id} with no errors${v.warning_count ? ` (${v.warning_count} warnings)` : ""}. Check it, then activate it.`
        : `Version ${v.id} has ${v.error_count} error(s) and cannot be activated. See its problem list.`);
      window.location.hash = `#/master/${v.id}`;
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(false);
      load();
    }
  };
  const active = versions.find((v) => v.status === "active");
  return (
    <>
      <section>
        <h2>Master data</h2>
        <p className="muted">
          Each import is a new version and is never edited. Only a version without errors can be activated; the worker
          uses the active version for SKU checks and UOM conversion. Format: docs/MASTER_DATA_FORMAT.md (synthetic v1).
        </p>
        <div className="actions">
          <label className="button">
            {busy ? "Importing…" : "Import workbook (.xlsx)…"}
            <input type="file" accept=".xlsx" hidden disabled={busy} onChange={(e) => { upload(e.target.files?.[0]); e.target.value = ""; }} />
          </label>
          <span className="muted">{active ? <>Active: version {active.id} ({active.source_name})</> : "No active version: SKU checks are not evaluated."}</span>
        </div>
        {error && <p className="error">{error}</p>}
        {info && <p className="muted">{info}</p>}
        <VersionTable versions={versions} onChange={load} setError={setError} />
      </section>
      <Overrides hasActive={!!active} />
    </>
  );
}

function VersionTable({ versions, onChange, setError }: {
  versions: MasterVersion[]; onChange: () => void; setError: (s: string) => void;
}) {
  const activate = (v: MasterVersion) => {
    if (!window.confirm(`Activate master data version ${v.id} (${v.source_name})? The current active version is retired. Documents processed from now on use version ${v.id}.`)) return;
    api.activateMaster(v.id).then(onChange).catch((e) => setError(msg(e)));
  };
  if (versions.length === 0) return <p className="muted">No master data imported yet.</p>;
  return (
    <table>
      <thead><tr><th>Version</th><th>Status</th><th>File</th><th>UOMs</th><th>Products</th><th>Variants</th><th>Pack levels</th><th>Errors</th><th>Warnings</th><th>Imported</th><th /></tr></thead>
      <tbody>
        {versions.map((v) => (
          <tr key={v.id}>
            <td><a href={`#/master/${v.id}`}>{v.id}</a></td>
            <td><VStatus s={v.status} /></td>
            <td>{v.source_name}</td>
            {["uoms", "products", "variants", "pack_levels"].map((k) => <td key={k} className="num">{v.counts[k] ?? ""}</td>)}
            <td className="num">{v.error_count || ""}</td>
            <td className="num">{v.warning_count || ""}</td>
            <td>{v.created_by} {when(v.created_at)}</td>
            <td>{v.status === "draft" || v.status === "retired" ? <button onClick={() => activate(v)}>Activate</button> : null}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const TABLES: { key: MasterTable; label: string }[] = [
  { key: "uoms", label: "UOM registry" },
  { key: "products", label: "Products" },
  { key: "variants", label: "Variants (SKUs)" },
  { key: "pack-levels", label: "Pack levels" },
];

export function MasterVersionPage({ id }: { id: number }) {
  const [v, setV] = useState<MasterVersionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [table, setTable] = useState<MasterTable>("uoms");
  const load = useCallback(() => api.masterVersion(id).then(setV).catch((e) => setError(msg(e))), [id]);
  useEffect(() => {
    load();
  }, [load]);
  if (!v) return <section>{error ?? "Loading…"}</section>;
  const errors = v.problems.filter((p) => p.level === "error");
  return (
    <>
      <section>
        <h2><a href="#/master">Master data</a> version {v.id} <VStatus s={v.status} /></h2>
        <p className="muted">
          {v.source_name} · sha256 {v.sha256.slice(0, 12)}… · imported by {v.created_by} {when(v.created_at)}
          {v.activated_at && <> · activated by {v.activated_by} {when(v.activated_at)}</>}
          {v.retired_at && <> · retired {when(v.retired_at)}</>}
        </p>
        <div className="actions">
          {(v.status === "draft" || v.status === "retired") && (
            <button onClick={() => window.confirm(`Activate version ${v.id}? The current active version is retired.`) &&
              api.activateMaster(v.id).then(load).catch((e) => setError(msg(e)))}>Activate</button>
          )}
        </div>
        {error && <p className="error">{error}</p>}
      </section>
      {v.problems.length > 0 && (
        <section>
          <h3>Problems ({errors.length} errors, {v.problems.length - errors.length} warnings)</h3>
          {errors.length > 0 && <p className="error">This version cannot be activated. Fix the workbook and import it again.</p>}
          <table>
            <thead><tr><th>Level</th><th>Code</th><th>Sheet</th><th>Row</th><th>Column</th><th>Message</th></tr></thead>
            <tbody>
              {v.problems.map((p, i) => (
                <tr key={i} className={p.level === "error" ? "blocking" : ""}>
                  <td>{p.level}</td><td>{p.code}</td><td>{p.sheet ?? ""}</td><td className="num">{p.row ?? ""}</td>
                  <td>{p.column ?? ""}</td><td>{p.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
      {v.status !== "invalid" && (
        <section>
          <div className="tabs">
            {TABLES.map((t) => <button key={t.key} className={table === t.key ? "on" : ""} onClick={() => setTable(t.key)}>{t.label}</button>)}
          </div>
          <Rows id={v.id} table={table} />
        </section>
      )}
    </>
  );
}

function Rows({ id, table }: { id: number; table: MasterTable }) {
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<{ total: number; rows: Record<string, unknown>[] } | null>(null);
  useEffect(() => {
    setOffset(0);
  }, [table, q]);
  useEffect(() => {
    const t = setTimeout(() => api.masterRows(id, table, q, offset).then(setData).catch(() => setData(null)), 200);
    return () => clearTimeout(t);
  }, [id, table, q, offset]);
  const cols = data?.rows.length ? Object.keys(data.rows[0]).filter((c) => c !== "id") : [];
  return (
    <>
      <div className="actions">
        <input placeholder="key starts with…" value={q} onChange={(e) => setQ(e.target.value)} />
        <span className="muted">{data ? `${data.total} rows` : ""}</span>
        {data && offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 100))}>Previous</button>}
        {data && offset + 100 < data.total && <button onClick={() => setOffset(offset + 100)}>Next</button>}
      </div>
      <table>
        <thead><tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
        <tbody>
          {data?.rows.map((r, i) => (
            <tr key={i}>{cols.map((c) => <td key={c} className={c === "factor" ? "num" : ""}>{fmt(r[c])}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function fmt(v: unknown) {
  if (v === null || v === undefined) return "";
  if (typeof v === "boolean") return v ? "yes" : "";
  if (Array.isArray(v)) return v.join(", ");
  return String(v);
}

// ---------------------------------------------------------------------------------------------------------------
// Customer pack overrides (§12.3)
// ---------------------------------------------------------------------------------------------------------------

const EMPTY: OverrideIn = { item: "", from_uom: "", to_uom: "", factor: "", effective_from: "", reason: "" };

function Overrides({ hasActive }: { hasActive: boolean }) {
  const [list, setList] = useState<PackOverride[]>([]);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [customer, setCustomer] = useState("");
  const [form, setForm] = useState<OverrideIn>(EMPTY);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => api.overrides().then(setList).catch((e) => setError(msg(e))), []);
  useEffect(() => {
    load();
    api.customers().then(setCustomers).catch(() => undefined);
  }, [load]);
  const set = (k: keyof OverrideIn) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value });
  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api.createOverride(customer, { ...form, effective_from: form.effective_from || null, reason: form.reason || null });
      setForm(EMPTY);
      load();
    } catch (err) {
      setError(msg(err));
    }
  };
  const action = (o: PackOverride, a: "approve" | "retire") => {
    const text = a === "approve"
      ? `Approve: for ${o.customer_code}, 1 ${o.from_uom} of ${o.item} = ${o.factor} ${o.to_uom}? It replaces the master data level for this customer.`
      : `Retire this override for ${o.customer_code}? The master data level applies again.`;
    if (!window.confirm(text)) return;
    api.overrideAction(o.id, a).then(load).catch((e) => setError(msg(e)));
  };
  return (
    <section>
      <h3>Customer pack overrides</h3>
      <p className="muted">
        A customer-specific pack level (e.g. their carton holds a different quantity). Checked against the active master
        data so conversions stay consistent; used only after approval. Never edited: retire and create a new one.
      </p>
      {error && <p className="error">{error}</p>}
      <form className="upload" onSubmit={create}>
        <label>Customer
          <select value={customer} onChange={(e) => setCustomer(e.target.value)} required>
            <option value="">select…</option>
            {customers.map((c) => <option key={c.code} value={c.code}>{c.code}</option>)}
          </select>
        </label>
        <label>Item (product or SKU)<input value={form.item} onChange={set("item")} required /></label>
        <label>1 × UOM<input value={form.from_uom} onChange={set("from_uom")} size={8} required /></label>
        <label>= factor<input value={form.factor} onChange={set("factor")} size={8} inputMode="decimal" pattern="[0-9]+(\.[0-9]+)?" title="exact decimal, dot as separator" required /></label>
        <label>× UOM<input value={form.to_uom} onChange={set("to_uom")} size={8} required /></label>
        <label>Effective from<input type="date" value={form.effective_from ?? ""} onChange={set("effective_from")} /></label>
        <label>Reason<input value={form.reason ?? ""} onChange={set("reason")} /></label>
        <button type="submit" disabled={!hasActive || !customer} title={hasActive ? "" : "activate a master data version first"}>Create draft</button>
      </form>
      {list.length > 0 && (
        <table>
          <thead><tr><th>#</th><th>Customer</th><th>Rule</th><th>From</th><th>Status</th><th>Reason</th><th>Created</th><th>Approved</th><th /></tr></thead>
          <tbody>
            {list.map((o) => (
              <tr key={o.id}>
                <td>{o.id}</td><td>{o.customer_code}</td>
                <td>{o.item}: 1 {o.from_uom} = {o.factor} {o.to_uom} <span className="muted">(v{o.level_version})</span></td>
                <td>{o.effective_from ?? ""}</td>
                <td><span className={`status o-${o.status}`}>{o.status}</span></td>
                <td>{o.reason ?? ""}</td>
                <td>{o.created_by} {when(o.created_at)}</td>
                <td>{o.approved_by ? `${o.approved_by} ${when(o.approved_at)}` : ""}</td>
                <td className="actions">
                  {o.status === "draft" && <button onClick={() => action(o, "approve")}>Approve</button>}
                  {o.status !== "retired" && <button onClick={() => action(o, "retire")}>Retire</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <details>
        <summary>History</summary>
        <AuditList entity="pack_override" />
      </details>
    </section>
  );
}
