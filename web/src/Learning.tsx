// Phase 5: suggestions (§17), regression corpus and runs (§23.1, §23.3), the approval gate (§8.1), version diff.
import { useCallback, useEffect, useState } from "react";
import {
  api,
  type CorpusEntry,
  type DiffEntry,
  type DocumentSummary,
  type Profile,
  type RegressionRun,
  type RegressionRunDetail,
  type RunMetrics,
  type Suggestion,
  type SuggestionDetail,
} from "./api";
import { when } from "./Profiles";

const msg = (e: unknown) => String((e as Error)?.message ?? e);
const pct = (a?: number, b?: number) => (b ? `${a}/${b} (${((100 * (a ?? 0)) / b).toFixed(1)}%)` : "—");
const short = (v: unknown) => (v === null || v === undefined ? "—" : typeof v === "string" ? v : JSON.stringify(v));

// ---------------------------------------------------------------------------------------------------------------
// Suggestions (customer page)
// ---------------------------------------------------------------------------------------------------------------

export function SuggestionsPanel({ code }: { code: string }) {
  const [list, setList] = useState<Suggestion[]>([]);
  const [status, setStatus] = useState("open");
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [open, setOpen] = useState<SuggestionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => api.suggestions(code, status).then((l) => { setList(l); setPicked(new Set()); })
    .catch((e) => setError(msg(e))), [code, status]);
  useEffect(() => { load(); }, [load]);

  const apply = async () => {
    if (!window.confirm(`Create a new draft profile version with ${picked.size} suggestion(s)? It still has to be tested, run against the regression corpus and approved.`)) return;
    try {
      const p = await api.applySuggestions(code, [...picked]);
      window.location.hash = `#/profiles/${p.id}`;
    } catch (e) {
      setError(msg(e));
    }
  };
  const reject = async (s: Suggestion) => {
    const why = window.prompt(`Reject “${s.description}”? Reason:`);
    if (!why) return;
    try {
      await api.rejectSuggestion(s.id, why);
      await load();
    } catch (e) {
      setError(msg(e));
    }
  };

  return (
    <section>
      <h3>Suggestions <span className="muted">(from confirmed corrections and teaching; never applied automatically)</span></h3>
      <div className="tabs">
        {["open", "approved", "rejected"].map((s) => (
          <button key={s} className={status === s ? "on" : ""} onClick={() => setStatus(s)}>{s}</button>
        ))}
      </div>
      {error && <p className="error">{error}</p>}
      <table>
        <thead><tr>{status === "open" && <th />}<th>#</th><th>Change</th><th>Evidence</th><th>Created</th>
          {status !== "open" && <th>Decision</th>}<th /></tr></thead>
        <tbody>
          {list.length === 0 && <tr><td colSpan={6} className="muted">No {status} suggestions.</td></tr>}
          {list.map((s) => (
            <tr key={s.id}>
              {status === "open" && <td><input type="checkbox" aria-label={`suggestion ${s.id}`} checked={picked.has(s.id)} onChange={(e) => {
                const n = new Set(picked);
                if (e.target.checked) n.add(s.id); else n.delete(s.id);
                setPicked(n);
              }} /></td>}
              <td>{s.id}</td>
              <td>{s.description}</td>
              <td><button className="link" onClick={() => api.suggestion(s.id).then(setOpen).catch((e) => setError(msg(e)))}>
                {s.evidence_count} example(s)</button></td>
              <td>{when(s.created_at)}</td>
              {status !== "open" && <td>{s.status} by {s.decided_by} {when(s.decided_at)}
                {s.result_profile_id && <> → <a href={`#/profiles/${s.result_profile_id}`}>new version</a></>}
                {s.decision_reason && <>: {s.decision_reason}</>}</td>}
              <td>{s.status === "open" && <button onClick={() => reject(s)}>Reject…</button>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {status === "open" && <p><button onClick={apply} disabled={picked.size === 0}>Create draft version from {picked.size} selected</button></p>}
      {open && (
        <div className="evidence-list">
          <p><b>#{open.id}</b> {open.description} <button onClick={() => setOpen(null)}>Close</button></p>
          <ul>
            {open.evidence.map((e, i) => (
              <li key={i}>
                <a href={`#/documents/${e.document_id}/review`}>{e.original_name}</a> · {e.source === "teach" ? "taught" : "approved correction"} by {e.actor} {when(e.at)}
                {Array.isArray(e.detail.lines) && <> · lines {(e.detail.lines as string[]).join(", ")}</>}
                {typeof e.detail.text_in_box === "string" && <> · text in box “{e.detail.text_in_box}”</>}
                {e.detail.profile_version !== undefined && <span className="muted"> · profile v{String(e.detail.profile_version)}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Regression corpus (customer page)
// ---------------------------------------------------------------------------------------------------------------

export function CorpusPanel({ code }: { code: string }) {
  const [list, setList] = useState<CorpusEntry[]>([]);
  const [docs, setDocs] = useState<DocumentSummary[]>([]);
  const [docId, setDocId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api.corpus(code).then(setList).catch((e) => setError(msg(e)));
    api.documents().then((d) => setDocs(d.filter((x) => x.customer_code === code))).catch(() => undefined);
  }, [code]);
  useEffect(load, [load]);
  const inCorpus = new Set(list.map((e) => e.document_id));
  const approved = docs.filter((d) => d.status === "approved" && !inCorpus.has(d.id));
  const others = docs.filter((d) => d.status !== "approved" && !inCorpus.has(d.id));

  const add = async (truth?: unknown) => {
    try {
      await api.addCorpus(code, Number(docId), truth);
      setDocId("");
      load();
    } catch (e) {
      setError(msg(e));
    }
  };
  const fromFile = async (f: File | undefined) => {
    if (!f) return;
    try {
      await add(JSON.parse(await f.text()));
    } catch (e) {
      setError(msg(e));
    }
  };
  const retire = async (e: CorpusEntry) => {
    if (!window.confirm(`Remove ${e.original_name} from the regression corpus? Runs made with it become out of date.`)) return;
    try {
      await api.retireCorpus(e.id);
      load();
    } catch (err) {
      setError(msg(err));
    }
  };
  const chosen = docs.find((d) => d.id === Number(docId));
  return (
    <section>
      <h3>Regression corpus <span className="muted">(§23.1: documents with ground truth; every new profile version is run against them)</span></h3>
      {error && <p className="error">{error}</p>}
      <table>
        <thead><tr><th>Document</th><th>Truth</th><th>Header fields</th><th>Lines</th><th>Added</th><th /></tr></thead>
        <tbody>
          {list.length === 0 && <tr><td colSpan={6} className="muted">No corpus yet: profile versions can be approved without a regression run until one exists.</td></tr>}
          {list.map((e) => (
            <tr key={e.id}>
              <td><a href={`#/documents/${e.document_id}/review`}>{e.original_name}</a></td>
              <td>{e.source === "approvedOrder" ? "approved order" : "truth file"} <span className={`tag ${e.truth_status === "verified" ? "ok" : "warn"}`}>{e.truth_status}</span></td>
              <td>{e.header_fields}</td><td>{e.lines}</td>
              <td>{e.added_by} {when(e.added_at)}</td>
              <td><button onClick={() => retire(e)}>Remove</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="upload">
        <label>Document
          <select value={docId} onChange={(e) => setDocId(e.target.value)}>
            <option value="">choose…</option>
            {approved.length > 0 && <optgroup label="approved (its approved values are the truth)">
              {approved.map((d) => <option key={d.id} value={d.id}>{d.original_name} (#{d.id})</option>)}
            </optgroup>}
            {others.length > 0 && <optgroup label="other (needs a truth file)">
              {others.map((d) => <option key={d.id} value={d.id}>{d.original_name} (#{d.id}, {d.status})</option>)}
            </optgroup>}
          </select>
        </label>
        <button onClick={() => add()} disabled={!chosen || chosen.status !== "approved"}>Add approved order</button>
        <label className="button">Add with a truth file…
          <input type="file" accept=".json,application/json" hidden disabled={!chosen} onChange={(e) => fromFile(e.target.files?.[0])} />
        </label>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Regression runs, gate and diff (profile page)
// ---------------------------------------------------------------------------------------------------------------

export function RegressionPanel({ p, dirty }: { p: Profile; dirty: boolean }) {
  const [runs, setRuns] = useState<RegressionRun[]>([]);
  const [gate, setGate] = useState<{ ok: boolean; detail: string } | null>(null);
  const [versions, setVersions] = useState<Profile[]>([]);
  const [other, setOther] = useState<number | null>(null);
  const [diff, setDiff] = useState<DiffEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api.profileRuns(p.id).then(setRuns).catch((e) => setError(msg(e)));
    api.gate(p.id).then(setGate).catch(() => undefined);
  }, [p.id]);
  useEffect(() => {
    load();
    api.profiles(p.customer_code).then((v) => {
      setVersions(v.filter((x) => x.id !== p.id));
      setOther(p.based_on_id ?? v.find((x) => x.id !== p.id)?.id ?? null);
    }).catch(() => undefined);
  }, [load, p.id, p.customer_code, p.based_on_id, p.sha256]);
  useEffect(() => {
    if (!runs.some((r) => r.status === "queued" || r.status === "running")) return;
    const t = setTimeout(load, 1500);
    return () => clearTimeout(t);
  }, [runs, load]);
  useEffect(() => {
    if (other === null) return;
    api.profileDiff(p.id, other).then(setDiff).catch((e) => setError(msg(e)));
  }, [other, p.id, p.sha256]);

  const run = async () => {
    try {
      await api.runRegression(p.id);
      load();
    } catch (e) {
      setError(msg(e));
    }
  };
  return (
    <>
      <section>
        <h3>Regression (§23.3)</h3>
        {gate && <p className={gate.ok ? "ok-text" : "warn-text"}>Approval gate: {gate.ok ? "passes" : "blocked"}: {gate.detail}</p>}
        {error && <p className="error">{error}</p>}
        <p><button onClick={run} disabled={dirty} title={dirty ? "save first: the run uses the saved content" : ""}>Run against the corpus</button></p>
        {runs.length > 0 && (
          <table>
            <thead><tr><th>Run</th><th>Status</th><th>Baseline</th><th>Line fields (this / baseline)</th><th>Regressions</th><th>Improvements</th><th>Requested</th></tr></thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td><a href={`#/regression-runs/${r.id}`}>#{r.id}</a>
                    {(!r.content_current || !r.corpus_current) && <span className="tag warn" title="the profile content or the corpus changed since">out of date</span>}</td>
                  <td>{r.status}{r.error ? `: ${r.error}` : ""}</td>
                  <td>{r.baseline_version ? `v${r.baseline_version}` : "none"}</td>
                  <td>{r.summary ? <>{pct(r.summary.candidate.line_fields_correct, r.summary.candidate.line_fields_scored)}{r.summary.baseline && <> / {pct(r.summary.baseline.line_fields_correct, r.summary.baseline.line_fields_scored)}</>}</> : ""}</td>
                  <td>{r.summary ? <span className={r.summary.regressions ? "tag bad" : "tag ok"}>{r.summary.regressions}</span> : ""}</td>
                  <td>{r.summary?.improvements ?? ""}</td>
                  <td>{r.requested_by} {when(r.requested_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <section>
        <h3>Compare with{" "}
          <select value={other ?? ""} onChange={(e) => setOther(e.target.value ? Number(e.target.value) : null)}>
            <option value="">—</option>
            {versions.map((v) => <option key={v.id} value={v.id}>v{v.version} ({v.status})</option>)}
          </select>
        </h3>
        {diff && (diff.length === 0 ? <p className="muted">No differences.</p> : (
          <table className="diff">
            <thead><tr><th>Path</th><th>Change</th><th>Other version</th><th>This version</th></tr></thead>
            <tbody>
              {diff.map((d) => (
                <tr key={d.path}><td><code>{d.path}</code></td><td>{d.change}</td><td><code>{short(d.old)}</code></td><td><code>{short(d.new)}</code></td></tr>
              ))}
            </tbody>
          </table>
        ))}
      </section>
    </>
  );
}

const METRICS: [keyof RunMetrics, string][] = [
  ["line_fields_correct", "Line fields correct"], ["lines_all_correct", "Lines fully correct"],
  ["header_correct", "Header fields correct"], ["missed_lines", "Missed lines"], ["extra_lines", "Extra lines"],
  ["silent_errors", "Silent errors (wrong, not flagged)"],
];

export function RunPage({ id }: { id: number }) {
  const [r, setR] = useState<RegressionRunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [why, setWhy] = useState<Record<string, string>>({});
  const load = useCallback(() => api.regressionRun(id).then(setR).catch((e) => setError(msg(e))), [id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (r && (r.status === "queued" || r.status === "running")) {
      const t = setTimeout(load, 1500);
      return () => clearTimeout(t);
    }
  }, [r, load]);
  if (!r) return <section>{error ?? "Loading…"}</section>;
  const explained = new Map(r.explanations.map((e) => [e.item_key, e]));
  const explain = async (key: string) => {
    try {
      setR(await api.explainRegression(id, key, why[key] ?? ""));
    } catch (e) {
      setError(msg(e));
    }
  };
  return (
    <section>
      <p><a href={`#/profiles/${r.profile_id}`}>← profile v{r.profile_version}</a></p>
      <h2>Regression run #{r.id} <span className="tag">{r.status}</span></h2>
      <p className="muted">v{r.profile_version} {r.baseline_version ? `against active v${r.baseline_version}` : "(no baseline: it is the active version or none is approved)"}
        {" "}· {r.corpus_entries} corpus document(s) · master data {r.master_version_id ? `v${r.master_version_id}` : "none"} · requested by {r.requested_by} {when(r.requested_at)}
        {!r.content_current && <span className="tag warn">profile changed since</span>}{!r.corpus_current && <span className="tag warn">corpus changed since</span>}</p>
      {error && <p className="error">{error}</p>}
      {r.error && <p className="error">{r.error}</p>}
      {r.summary && (
        <table>
          <thead><tr><th>Totals</th><th>This version</th><th>Baseline</th></tr></thead>
          <tbody>
            {METRICS.map(([k, label]) => (
              <tr key={k}><td>{label}</td><td>{r.summary!.candidate[k] ?? 0}</td><td>{r.summary!.baseline ? r.summary!.baseline[k] ?? 0 : "—"}</td></tr>
            ))}
            <tr><td>Regressions / improvements</td><td colSpan={2}>{r.summary.regressions} / {r.summary.improvements}{r.summary.errors ? ` · ${r.summary.errors} document error(s)` : ""}</td></tr>
          </tbody>
        </table>
      )}
      {r.results.map((it) => (
        <div key={it.entry_id} className="run-doc">
          <h3><a href={`#/documents/${it.document_id}/review`}>{it.document}</a> <span className={`tag ${it.truth_status === "verified" ? "ok" : "warn"}`}>truth {it.truth_status}</span></h3>
          {it.error && <p className="error">{it.error}</p>}
          {it.candidate && <p className="muted">line fields {pct(it.candidate.line_fields_correct, it.candidate.line_fields_scored)}
            {it.baseline && <> (baseline {pct(it.baseline.line_fields_correct, it.baseline.line_fields_scored)})</>}
            {" "}· silent errors {it.candidate.silent_errors}</p>}
          {it.changes && it.changes.length > 0 && (
            <table>
              <thead><tr><th>Field</th><th>Change</th><th>Truth</th><th>Baseline read</th><th>This version reads</th><th>Explanation</th></tr></thead>
              <tbody>
                {it.changes.map((c) => {
                  const ex = explained.get(c.key);
                  return (
                    <tr key={c.key}>
                      <td>{c.key.split(":").slice(1).join(":")}</td>
                      <td><span className={`tag ${c.kind === "regression" ? "bad" : "ok"}`}>{c.kind}</span></td>
                      <td>{c.truth ?? ""}</td><td>{c.before ?? "—"}</td><td>{c.after ?? "—"}</td>
                      <td>{c.kind !== "regression" ? "" : ex ? <>{ex.reason} <span className="muted">({ex.actor})</span></> : (
                        <span className="explain">
                          <input placeholder="why this is acceptable" value={why[c.key] ?? ""} onChange={(e) => setWhy({ ...why, [c.key]: e.target.value })} />
                          <button onClick={() => explain(c.key)} disabled={!(why[c.key] ?? "").trim()}>Explain</button>
                        </span>
                      )}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {it.changes && it.changes.length === 0 && !it.error && <p className="muted">No changes against the baseline.</p>}
        </div>
      ))}
    </section>
  );
}
