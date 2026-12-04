import { CorpusPanel, RegressionPanel, SuggestionsPanel } from "./Learning";
import { BootstrapPanel } from "./Llm";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type AuditEvent,
  type Customer,
  type Problem,
  type Profile,
  type ProfileAction,
  type ProfileDetail,
  type ProfileJson,
} from "./api";

// Step 2.4: customers, profile versions and the §8.1 lifecycle; profile editor (JSON with live schema validation,
// plus forms for policies and dictionaries). The server enforces every rule; the UI only offers allowed actions.

const msg = (e: unknown) => String((e as Error)?.message ?? e);

export function ProfileStatus({ p }: { p: Pick<Profile, "status" | "is_active"> }) {
  return (
    <>
      <span className={`status p-${p.status}`}>{p.status}</span>
      {p.is_active && <span className="tag ok">active</span>}
    </>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Customers
// ---------------------------------------------------------------------------------------------------------------

export function Customers() {
  const [list, setList] = useState<Customer[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const load = useCallback(() => api.customers().then(setList).catch((e) => setError(msg(e))), []);
  useEffect(() => {
    load();
  }, [load]);
  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.createCustomer(code, name || null);
      window.location.hash = `#/customers/${encodeURIComponent(code)}`;
    } catch (err) {
      setError(msg(err));
    }
  };
  return (
    <>
      <section>
        <h2>Customers and profiles</h2>
        {error && <p className="error">{error}</p>}
        <table>
          <thead><tr><th>Code</th><th>Name</th><th>Active (production)</th><th>Newest version</th></tr></thead>
          <tbody>
            {list.map((c) => (
              <tr key={c.code}>
                <td><a href={`#/customers/${encodeURIComponent(c.code)}`}>{c.code}</a></td>
                <td>{c.name}</td>
                <td>{c.active_profile ? <>v{c.active_profile.version}</> : <span className="muted">none: production uploads are refused</span>}</td>
                <td>{c.latest_profile ? <>v{c.latest_profile.version} <ProfileStatus p={c.latest_profile} /></> : <span className="muted">no profile</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section>
        <h3>New customer</h3>
        <form className="upload" onSubmit={create}>
          <label>Code<input value={code} onChange={(e) => setCode(e.target.value.toUpperCase())} pattern="[A-Z0-9_\-]{1,40}" required /></label>
          <label>Name<input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} /></label>
          <button type="submit" disabled={!code}>Create</button>
        </form>
      </section>
    </>
  );
}

export function CustomerPage({ code }: { code: string }) {
  const [versions, setVersions] = useState<Profile[]>([]);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => api.profiles(code).then(setVersions).catch((e) => setError(msg(e))), [code]);
  useEffect(() => {
    load();
  }, [load]);
  const fromFile = async (f: File | undefined) => {
    if (!f) return;
    try {
      const profile = JSON.parse(await f.text()) as ProfileJson;
      const p = await api.newProfileVersion(code, { profile, note: `from file ${f.name}` });
      window.location.hash = `#/profiles/${p.id}`;
    } catch (e) {
      setError(msg(e));
    }
  };
  return (
    <>
    <section>
      <h2>{code}: profile versions</h2>
      <p className="muted">
        Production uploads use the <b>active</b> approved version. Draft and testing versions run only in test mode.
        Approved versions never change: edit by creating a new version.
      </p>
      {error && <p className="error">{error}</p>}
      <table>
        <thead><tr><th>Version</th><th>Status</th><th>Created</th><th>Approved</th><th>Based on</th><th>Note</th></tr></thead>
        <tbody>
          {versions.map((p) => (
            <tr key={p.id}>
              <td><a href={`#/profiles/${p.id}`}>v{p.version}</a></td>
              <td><ProfileStatus p={p} /></td>
              <td>{p.created_by ?? ""} {when(p.imported_at)}{p.source && p.source !== "app" ? <span className="muted"> · file {p.source}</span> : null}</td>
              <td>{p.approved_by ? `${p.approved_by} ${when(p.approved_at)}` : ""}</td>
              <td>{p.based_on_id ? versionOf(versions, p.based_on_id) : ""}</td>
              <td>{p.note ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="actions" style={{ marginTop: 12 }}>
        {versions.length > 0 && (
          <button onClick={() => api.newProfileVersion(code, { based_on_id: versions[0].id })
            .then((p) => { window.location.hash = `#/profiles/${p.id}`; }).catch((e) => setError(msg(e)))}>
            New version from v{versions[0].version}
          </button>
        )}
        <label className="button">
          New version from a JSON file…
          <input type="file" accept=".json,application/json" hidden onChange={(e) => fromFile(e.target.files?.[0])} />
        </label>
      </div>
      <AuditList entity="customer_profile" ids={versions.map((v) => v.id)} />
    </section>
    <SuggestionsPanel code={code} />
    <CorpusPanel code={code} />
    <BootstrapPanel code={code} />
    </>
  );
}

function versionOf(vs: Profile[], id: number) {
  const v = vs.find((x) => x.id === id);
  return v ? `v${v.version}` : `#${id}`;
}

export function when(s: string | null | undefined) {
  return s ? new Date(s).toLocaleString() : "";
}

// ---------------------------------------------------------------------------------------------------------------
// Profile editor
// ---------------------------------------------------------------------------------------------------------------

const ACTIONS: Record<string, { action: ProfileAction; label: string }[]> = {
  draft: [{ action: "start-testing", label: "Start testing" }],
  testing: [{ action: "submit-approval", label: "Submit for approval" }, { action: "withdraw", label: "Back to draft" }],
  pendingApproval: [{ action: "approve", label: "Approve" }, { action: "withdraw", label: "Withdraw" }],
  approved: [],
  retired: [],
};

type Schema = { $defs?: Record<string, { properties?: Record<string, { enum?: string[]; default?: unknown }> }> };

export function ProfileEditor({ id }: { id: number }) {
  const [p, setP] = useState<ProfileDetail | null>(null);
  const [schema, setSchema] = useState<Schema | null>(null);
  const [text, setText] = useState("");
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [tab, setTab] = useState<"forms" | "json">("forms");

  const load = useCallback(async () => {
    try {
      const d = await api.profile(id);
      setP(d);
      setText(JSON.stringify(d.profile, null, 2));
      setError(null);
    } catch (e) {
      setError(msg(e));
    }
  }, [id]);
  useEffect(() => {
    load();
    api.profileSchema().then((s) => setSchema(s as Schema)).catch(() => undefined);
  }, [load]);

  const [parsed, parseError] = useMemo<[ProfileJson | null, string | null]>(() => {
    try {
      const v = JSON.parse(text);
      return v && typeof v === "object" && !Array.isArray(v) ? [v as ProfileJson, null] : [null, "a profile must be a JSON object"];
    } catch (e) {
      return [null, msg(e)];
    }
  }, [text]);

  // live validation against the server's schema + model rules (debounced)
  const seq = useRef(0);
  useEffect(() => {
    if (!parsed) return;
    const n = ++seq.current;
    const t = setTimeout(() => {
      api.validateProfile(parsed).then((r) => { if (n === seq.current) setProblems(r.problems); }).catch(() => undefined);
    }, 400);
    return () => clearTimeout(t);
  }, [parsed]);

  if (!p) return <section>{error ?? "Loading…"}</section>;
  const editable = p.status === "draft" || p.status === "testing";
  const dirty = parsed !== null && JSON.stringify(parsed) !== JSON.stringify(p.profile);
  const update = (f: (d: ProfileJson) => ProfileJson) => parsed && setText(JSON.stringify(f(parsed), null, 2));

  const save = async () => {
    if (!parsed) return;
    try {
      await api.saveProfile(id, parsed, p.sha256);
      setInfo(p.status === "testing" ? "Saved. The version is back in draft: test it again." : "Saved.");
      await load();
    } catch (e) {
      setError(msg(e));
    }
  };
  const act = async (action: ProfileAction) => {
    let note: string | null = null;
    if (action === "approve") {
      if (!window.confirm(`Approve ${p.customer_code} v${p.version} for production? It becomes the active version and the current active version is retired.\n\nThe regression gate (§8.1) is checked first.`)) return;
    }
    if (action === "retire" && p.is_active) {
      if (!window.confirm(`v${p.version} is the active version. Retiring it stops production uploads for ${p.customer_code} until another version is approved. Continue?`)) return;
    }
    if (action === "rollback") {
      note = window.prompt(`Make v${p.version} the active version again? Reason (kept in the audit history):`);
      if (note === null) return;
    }
    try {
      await api.profileAction(id, action, note);
      setInfo(null);
      await load();
    } catch (e) {
      setError(msg(e));
    }
  };
  const newVersion = () => api.newProfileVersion(p.customer_code, { based_on_id: p.id })
    .then((n) => { window.location.hash = `#/profiles/${n.id}`; }).catch((e) => setError(msg(e)));

  return (
    <>
      <section>
        <h2>
          <a href={`#/customers/${encodeURIComponent(p.customer_code)}`}>{p.customer_code}</a> v{p.version} <ProfileStatus p={p} />
        </h2>
        <p className="muted">
          sha256 {p.sha256.slice(0, 12)}… · created by {p.created_by ?? "?"} {when(p.imported_at)}
          {p.approved_by && <> · approved by {p.approved_by} {when(p.approved_at)}</>}
          {p.retired_at && <> · retired {when(p.retired_at)}</>}
        </p>
        <div className="actions">
          {(ACTIONS[p.status] ?? []).map((a) => (
            <button key={a.action} onClick={() => act(a.action)} disabled={a.action !== "withdraw" && dirty}
              title={dirty ? "save or discard your changes first" : ""}>{a.label}</button>
          ))}
          {p.status !== "retired" && <button onClick={() => act("retire")}>Retire</button>}
          {p.approved_at && !p.is_active && <button onClick={() => act("rollback")}>Roll back to this version</button>}
          <button onClick={newVersion}>New version from this</button>
        </div>
        {!editable && <p className="muted">This version is {p.status} and cannot change. Create a new version to edit.</p>}
        {error && <p className="error">{error}</p>}
        {info && <p className="muted">{info}</p>}
      </section>
      <section>
        <div className="tabs">
          <button className={tab === "forms" ? "on" : ""} onClick={() => setTab("forms")}>Policies and dictionaries</button>
          <button className={tab === "json" ? "on" : ""} onClick={() => setTab("json")}>JSON</button>
          <span className="spacer" />
          {editable && <>
            <button onClick={() => setText(JSON.stringify(p.profile, null, 2))} disabled={!dirty}>Discard</button>
            <button onClick={save} disabled={!dirty || !parsed || problems.length > 0}>Save</button>
          </>}
        </div>
        {parseError ? <p className="error">JSON: {parseError}</p> : problems.length > 0 ? (
          <ul className="problems">{problems.map((x, i) => <li key={i}><code>{x.path || "/"}</code> {x.message}</li>)}</ul>
        ) : <p className="ok-text">Valid profile.</p>}
        {tab === "json" ? (
          <textarea className="json" value={text} onChange={(e) => setText(e.target.value)} readOnly={!editable} spellCheck={false} />
        ) : parsed ? (
          <ProfileForms data={parsed} schema={schema} editable={editable} update={update} />
        ) : <p className="muted">Fix the JSON first.</p>}
      </section>
      <RegressionPanel p={p} dirty={dirty} />
      <section>
        <h3>History</h3>
        <AuditList entity="customer_profile" ids={[p.id]} />
      </section>
    </>
  );
}

const DICTS = ["colour", "size", "uom", "deliveryTerm"] as const;
type Entry = string | { value: string; confirmed?: boolean; note?: string | null };

function ProfileForms({ data, schema, editable, update }: {
  data: ProfileJson; schema: Schema | null; editable: boolean; update: (f: (d: ProfileJson) => ProfileJson) => void;
}) {
  const policyDefs = schema?.$defs?.Policies?.properties ?? {};
  const policies = (data.policies ?? {}) as Record<string, string>;
  const dicts = (data.dictionaries ?? {}) as Record<string, Record<string, Entry>>;
  const setPolicy = (k: string, v: string) => update((d) => ({ ...d, policies: { ...policies, [k]: v } }));
  const setDict = (name: string, entries: Record<string, Entry>) =>
    update((d) => ({ ...d, dictionaries: { ...dicts, [name]: entries } }));
  return (
    <div className="forms">
      <div>
        <h3>Policies</h3>
        <p className="muted">Business decisions (§27) are per-customer settings. Grey values are the defaults.</p>
        <table className="narrow">
          <tbody>
            {Object.entries(policyDefs).map(([k, def]) => (
              <tr key={k}>
                <th>{k}</th>
                <td>
                  <select value={policies[k] ?? ""} disabled={!editable}
                    onChange={(e) => e.target.value ? setPolicy(k, e.target.value) : update((d) => {
                      const { [k]: _, ...rest } = policies;
                      return { ...d, policies: rest };
                    })}>
                    <option value="">default ({String(def.default)})</option>
                    {(def.enum ?? []).map((v) => <option key={v} value={v}>{v}</option>)}
                  </select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div>
        <h3>Dictionaries</h3>
        <p className="muted">PO text → normalized value. Unconfirmed entries are used but raise a review issue.</p>
        {DICTS.map((name) => (
          <DictTable key={name} name={name} entries={dicts[name] ?? {}} editable={editable} onChange={(e) => setDict(name, e)} />
        ))}
      </div>
    </div>
  );
}

function DictTable({ name, entries, editable, onChange }: {
  name: string; entries: Record<string, Entry>; editable: boolean; onChange: (e: Record<string, Entry>) => void;
}) {
  const [k, setK] = useState("");
  const [v, setV] = useState("");
  const rows = Object.entries(entries);
  const norm = (e: Entry) => (typeof e === "string" ? { value: e, confirmed: true, note: null } : { confirmed: false, note: null, ...e });
  const put = (key: string, e: { value: string; confirmed: boolean; note: string | null }) =>
    onChange({ ...entries, [key]: e.confirmed && !e.note ? e.value : { value: e.value, confirmed: e.confirmed, ...(e.note ? { note: e.note } : {}) } });
  return (
    <details open={rows.length > 0}>
      <summary>{name} ({rows.length})</summary>
      <table className="narrow">
        <thead><tr><th>PO text</th><th>Value</th><th>Confirmed</th><th /></tr></thead>
        <tbody>
          {rows.map(([key, e]) => {
            const n = norm(e);
            return (
              <tr key={key}>
                <td><code>{key}</code></td>
                <td><input value={n.value} disabled={!editable} onChange={(ev) => put(key, { ...n, value: ev.target.value })} /></td>
                <td><input type="checkbox" checked={n.confirmed} disabled={!editable} onChange={(ev) => put(key, { ...n, confirmed: ev.target.checked })} /></td>
                <td>{editable && <button onClick={() => { const { [key]: _, ...rest } = entries; onChange(rest); }}>Remove</button>}</td>
              </tr>
            );
          })}
          {editable && (
            <tr>
              <td><input value={k} onChange={(e) => setK(e.target.value)} placeholder="PO text" /></td>
              <td><input value={v} onChange={(e) => setV(e.target.value)} placeholder="value" /></td>
              <td />
              <td><button disabled={!k || !v || k in entries} onClick={() => { put(k, { value: v, confirmed: false, note: null }); setK(""); setV(""); }}>Add (unconfirmed)</button></td>
            </tr>
          )}
        </tbody>
      </table>
    </details>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Audit
// ---------------------------------------------------------------------------------------------------------------

export function AuditList({ entity, ids }: { entity?: string; ids?: number[] }) {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const key = ids?.join(",") ?? "";
  useEffect(() => {
    const one = ids?.length === 1 ? ids[0] : undefined;
    api.audit(entity, one)
      .then((all) => setEvents(ids ? all.filter((e) => e.entity_id !== null && ids.includes(e.entity_id)) : all))
      .catch(() => setEvents([]));
  }, [entity, key]); // ids is compared by value through key
  if (events.length === 0) return <p className="muted">No history.</p>;
  return (
    <table className="audit">
      <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Entity</th><th>Detail</th></tr></thead>
      <tbody>
        {events.map((e) => (
          <tr key={e.id}>
            <td>{when(e.at)}</td><td>{e.actor}</td><td>{e.action}</td><td>{e.entity} {e.entity_id ?? ""}</td>
            <td className="detail">{Object.entries(e.detail).filter(([, v]) => v !== null).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(" · ")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function AuditPage() {
  const [entity, setEntity] = useState("");
  return (
    <section>
      <h2>Audit history</h2>
      <label>Entity{" "}
        <select value={entity} onChange={(e) => setEntity(e.target.value)}>
          <option value="">all</option>
          {["document", "customer", "customer_profile", "master_version", "pack_override"].map((x) => <option key={x}>{x}</option>)}
        </select>
      </label>
      <AuditList entity={entity || undefined} />
    </section>
  );
}
