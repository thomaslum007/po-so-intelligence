// Phase 6 (ADR-011): local LLM assistance in the UI. Everything the model says is shown labelled as LLM output; a
// proposal changes nothing until a reviewer applies it (with a reason), and a bootstrapped profile is only a draft.

import { useCallback, useEffect, useState } from "react";
import {
  api,
  type BootstrapResult,
  type Explanation,
  type Health,
  type Issue,
  type LlmJob,
  type Order,
  type Proposal,
  type Sample,
} from "./api";

const msg = (e: unknown) => String((e as Error)?.message ?? e);
const POLL_MS = 3000;

export const llmOn = (h: Health | null) => !!h && h.llm_engine !== "none";

/** Polls a job until it is done or failed. */
function useJob(id: number | null, refresh = 0): LlmJob | null {
  const [job, setJob] = useState<LlmJob | null>(null);
  useEffect(() => {
    if (id === null) { setJob(null); return; }
    let stop = false;
    let timer: number | undefined;
    const tick = () => api.llmJob(id).then((j) => {
      if (stop) return;
      setJob(j);
      if (j.status === "queued" || j.status === "running") timer = window.setTimeout(tick, POLL_MS);
    }).catch(() => { if (!stop) timer = window.setTimeout(tick, POLL_MS * 2); });
    tick();
    return () => { stop = true; window.clearTimeout(timer); };
  }, [id, refresh]);
  return job;
}

function JobState({ job }: { job: LlmJob }) {
  if (job.status === "queued") return <p className="muted">Waiting for the worker… (the local model takes about 1–2 minutes per page on this PC)</p>;
  if (job.status === "running") return <p className="muted">The local model is reading… started {new Date(job.started_at ?? job.requested_at).toLocaleTimeString()}</p>;
  if (job.status === "failed") return <p className="error">LLM job #{job.id} failed: {job.error}</p>;
  return null;
}

// ---------------------------------------------------------------------------------------------------------------
// Fallback proposal (§10.2)
// ---------------------------------------------------------------------------------------------------------------

export function ProposalPanel({ docId, order, editable, pageNo, onApplied }: {
  docId: number; order: Order; editable: boolean; pageNo: number; onApplied: (o: Order) => void;
}) {
  const [jobId, setJobId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [useHeader, setUseHeader] = useState(true);
  const [useLines, setUseLines] = useState(true);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);
  const job = useJob(jobId, tick);

  useEffect(() => { // reopen the newest proposal for this document
    api.llmJobs({ document_id: docId, kind: "fallback" }).then((js) => { if (js.length) setJobId(js[0].id); }).catch(() => undefined);
  }, [docId]);

  const ask = async () => {
    setError(null);
    try {
      setJobId((await api.requestProposal(docId, order.extraction_id, pageNo)).id);
    } catch (e) { setError(msg(e)); }
  };
  const apply = async () => {
    if (!job) return;
    setBusy(true);
    setError(null);
    try {
      onApplied(await api.applyProposal(job.id, order.extraction_id, useHeader, useLines, reason));
      setReason("");
      setTick((t) => t + 1); // refresh "applied"
    } catch (e) { setError(msg(e)); } finally { setBusy(false); }
  };

  const p = job?.status === "done" ? job.output as Proposal : null;
  const fields = p ? [...new Set(p.lines.flatMap((l) => Object.keys(l).filter((k) => l[k])))] : [];
  return (
    <section className="llm-panel">
      <>
        <h3>LLM proposal <span className="llm-tag">local LLM</span></h3>
        <p className="muted small">When the profile's rules read a page wrongly, the local model can propose its reading. Every
          value must be printed on the page (others are dropped); the lines are compared with the printed total and line
          count. Applying replaces the lines read on that page and flags every value for review.</p>
        {editable && <button onClick={ask} disabled={job?.status === "queued" || job?.status === "running"}>Ask the local LLM to read page {pageNo}</button>}
        {error && <p className="error">{error}</p>}
        {job && <JobState job={job} />}
        {p && job && <>
          <p className="small">Proposal #{job.id} for page {p.page} by {job.model} ({job.seconds ?? "?"} s), requested by {job.requested_by}.</p>
          <div className="banner">
            {p.reconciliation.map((c) => <span key={c.check} className={`recon r-${c.status}`}>{c.check}: {c.detail}</span>)}
          </div>
          {p.disagreements.length > 0
            ? <ul className="error small">{p.disagreements.map((d) => <li key={d}>{d}</li>)}</ul>
            : <p className="ok-text small">No disagreement with the document's own totals.</p>}
          <table className="narrow"><tbody>
            {Object.entries(p.header).map(([k, v]) => <tr key={k}><th>{k}</th><td>{v?.raw ?? <span className="muted">not found</span>}</td></tr>)}
          </tbody></table>
          <table className="grid small"><thead><tr><th>#</th>{fields.map((f) => <th key={f}>{f}</th>)}</tr></thead>
            <tbody>{p.lines.map((l, i) => <tr key={i}><td>{i + 1}</td>{fields.map((f) => <td key={f}>{l[f]?.raw ?? ""}</td>)}</tr>)}</tbody>
          </table>
          {p.dropped.length > 0 && <p className="warn-text small">Dropped: {p.dropped.map((d) => `${d.where} ${d.field} “${d.value}” (${d.reason ?? "not printed on the page"})`).join("; ")}</p>}
          {job.applied.map((a) => <p key={a.revision} className="muted small">Applied by {a.actor} {new Date(a.at).toLocaleString()} → revision {a.revision}{a.reason ? ` (${a.reason})` : ""}</p>)}
          {editable && <p>
            <label><input type="checkbox" checked={useHeader} onChange={(e) => setUseHeader(e.target.checked)} /> header values</label>{" "}
            <label><input type="checkbox" checked={useLines} onChange={(e) => setUseLines(e.target.checked)} /> lines (replace page {p.page})</label>{" "}
            <input className="reason" placeholder="reason: what you compared it with (required)" value={reason} onChange={(e) => setReason(e.target.value)} />{" "}
            <button className="primary" onClick={apply} disabled={busy || !reason.trim() || !(useHeader || useLines)}>Apply proposal</button>
          </p>}
        </>}
      </>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Issue explanation (§15.1)
// ---------------------------------------------------------------------------------------------------------------

export function ExplainIssue({ docId, revision, issue }: { docId: number; revision: number; issue: Issue }) {
  const [jobId, setJobId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const job = useJob(jobId);
  const e = job?.status === "done" ? job.output as Explanation : null;
  if (jobId === null) {
    return <>
      <button className="small" title="ask the local LLM to explain this issue (it sees only this issue and its cells)"
        onClick={(ev) => { ev.stopPropagation(); api.explainIssue(docId, revision, issue.seq).then((j) => setJobId(j.id)).catch((x) => setError(msg(x))); }}>
        Explain
      </button>
      {error && <div className="error small">{error}</div>}
    </>;
  }
  return (
    <div className="llm-explain small" onClick={(ev) => ev.stopPropagation()}>
      {job && <JobState job={job} />}
      {e && <>
        <span className="llm-tag">LLM explanation · {e.model} · check against the document</span>
        <div>{e.explanation}</div>
        {e.checks.length > 0 && <ul>{e.checks.map((c) => <li key={c}>{c}</li>)}</ul>}
      </>}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Profile bootstrapping (§8.4)
// ---------------------------------------------------------------------------------------------------------------

export function BootstrapPanel({ code }: { code: string }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [jobId, setJobId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const job = useJob(jobId);

  const load = useCallback(() => {
    api.samples(code).then(setSamples).catch((e) => setError(msg(e)));
    api.llmJobs({ customer: code, kind: "bootstrap" }).then((js) => { if (js.length) setJobId(js[0].id); }).catch(() => undefined);
  }, [code]);
  useEffect(() => { api.health().then(setHealth).catch(() => undefined); load(); }, [load]);

  if (!llmOn(health)) return null;
  const upload = async (files: FileList | null) => {
    setError(null);
    for (const f of Array.from(files ?? [])) {
      try { await api.addSample(code, f); } catch (e) { setError(msg(e)); }
    }
    load();
  };
  const start = async () => {
    setError(null);
    try { setJobId((await api.bootstrap(code, [...chosen])).id); } catch (e) { setError(msg(e)); }
  };
  const toggle = (id: number) => setChosen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const b = job?.status === "done" ? job.output as BootstrapResult : null;
  return (
    <section className="llm-panel">
      <h3>Draft a profile from samples <span className="llm-tag">local LLM</span></h3>
      <p className="muted small">Upload 2–5 sample POs of this customer (PDFs with a text layer). The local model proposes the
        table layout and header labels; everything is checked against the samples, and date formats, number separators
        and dictionaries are worked out by rules. The result is a <b>draft</b> version with its assumptions in the notes.</p>
      <p><input type="file" accept="application/pdf" multiple onChange={(e) => { upload(e.target.files); e.target.value = ""; }} /></p>
      {samples.length > 0 && <table className="narrow"><tbody>
        {samples.map((s) => <tr key={s.id}>
          <td><input type="checkbox" checked={chosen.has(s.id)} onChange={() => toggle(s.id)} /></td>
          <td>{s.original_name}</td><td className="muted">{Math.round(s.size_bytes / 1024)} KB · {s.sha256.slice(0, 10)}…</td>
        </tr>)}
      </tbody></table>}
      <button onClick={start} disabled={chosen.size < 2 || chosen.size > 5 || job?.status === "queued" || job?.status === "running"}>
        Draft profile from {chosen.size} sample(s)
      </button>
      {error && <p className="error">{error}</p>}
      {job && <JobState job={job} />}
      {b && job && <div className="small">
        <p>Job #{job.id} by {job.model} ({job.seconds ?? "?"} s):{" "}
          {job.result_profile_id
            ? <a href={`#/profiles/${job.result_profile_id}`}>new draft version</a>
            : <span className="error">no profile created ({b.problems.map((p) => `${p.path}: ${p.message}`).join("; ")})</span>}
        </p>
        {b.samples.length > 0 && <p>Sample test runs: {b.samples.map((s) => `#${s.index}: ${s.lines} lines${s.blocking.length ? ` (blocking ${s.blocking.join(", ")})` : ""}`).join(" · ")}</p>}
        <b>Assumptions</b><ul>{b.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
        {b.rejected.length > 0 && <><b>Rejected proposals</b><ul className="warn-text">{b.rejected.map((a) => <li key={a}>{a}</li>)}</ul></>}
      </div>}
    </section>
  );
}
