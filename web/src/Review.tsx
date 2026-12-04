// Phase 3 review screen (§16): original document with evidence highlight, header panel, line grid with inline
// editing, reconciliation banner, issues, bulk correction, add/delete lines, approve/reject, history.
//
// The browser never computes business values. Every edit is sent to the server as a recorded correction; the server
// rebuilds the order with the same deterministic code and returns the new revision. Converted and derived values
// (SKU key, base quantity) are read-only and recompute (§12.8).

import { createColumnHelper, flexRender, tableFeatures, useTable } from "@tanstack/react-table";
import * as pdfjs from "pdfjs-dist";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type Cell,
  type Change,
  type Correction,
  type DocumentSummary,
  type Health,
  type Issue,
  type Line,
  type Order,
  type Revision,
} from "./api";
import { ExplainIssue, llmOn, ProposalPanel } from "./Llm";

pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).toString();

const msg = (e: unknown) => String((e as Error)?.message ?? e);
const EDITABLE_DOC = new Set(["pending_review", "exception"]);
// Reading problems a reviewer may resolve by checking the document (server: po_core.review.ACKNOWLEDGEABLE)
const ACKNOWLEDGEABLE = new Set(["ROWS_AFTER_TOTAL", "UNKNOWN_ROW", "TABLE_COMMENT_ROW", "WORD_CROSSES_COLUMN",
  "TOTAL_ROW_NOT_FOUND", "SIZE_ATTRIBUTE_UNCONFIRMED", "LLM_RECONCILIATION"]);

// Canonical input hints (the server parses manual input in one fixed form, never the document's format)
const NUMERIC = new Set(["quantity", "unitPrice", "amount", "printedPackQty", "printedPackageCount", "rowTotal"]);
const DICT = new Set(["colour", "size", "uom", "priceUom", "productCode"]);
function hint(field: string): string {
  if (NUMERIC.has(field)) return "number, e.g. 1234.5 (no thousands separator)";
  if (field === "lineDeliveryDate" || field.toLowerCase().includes("date")) return "date YYYY-MM-DD";
  if (field === "uom" || field === "priceUom") return "dictionary entry or UOM code";
  if (field === "colour" || field === "size") return "dictionary entry or value";
  return "text";
}

/** Text shown in the editor: what to edit from. */
function editText(c: Cell | undefined): string {
  if (!c) return "";
  if (c.edit) return c.raw ?? "";
  const v = c.value;
  if (v === null || v === undefined) return c.raw ?? "";
  return String(v);
}

function show(c: Cell | undefined): string {
  if (!c) return "";
  const v = c.value;
  if (v === null || v === undefined) return c.raw ?? "";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

type Sel = { kind: "header"; field: string } | { kind: "line"; key: string; field: string };
const selId = (s: Sel | null) => (s ? (s.kind === "header" ? `h:${s.field}` : `l:${s.key}:${s.field}`) : "");

// ---------------------------------------------------------------------------------------------------------------
// PDF viewer with evidence box
// ---------------------------------------------------------------------------------------------------------------

export const TEACH_FIELDS = ["poNumber", "poDate", "delivery", "destination", "paymentTerms", "incoterm", "currency",
  "specialInstructions", "printedTotalQuantity", "printedTotalPackages", "printedTotalAmount", "printedLineCount"];
export type TeachBox = { page: number; x0: number; top: number; x1: number; bottom: number };

function PdfView({ url, pages, pageNo, setPageNo, cell, onTeach }: {
  url: string; pages: number[]; pageNo: number; setPageNo: (n: number) => void; cell: Cell | undefined;
  onTeach?: (box: TeachBox, field: string) => Promise<void>;
}) {
  const [teaching, setTeaching] = useState(false);
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number; done: boolean } | null>(null);
  const [teachField, setTeachField] = useState(TEACH_FIELDS[0]);
  const pageDiv = useRef<HTMLDivElement>(null);
  const at = (e: React.MouseEvent) => {
    const r = pageDiv.current!.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  };
  const canvas = useRef<HTMLCanvasElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const holder = useRef<HTMLDivElement>(null);
  const [doc, setDoc] = useState<pdfjs.PDFDocumentProxy | null>(null);
  const [scale, setScale] = useState(1);
  const [zoom, setZoom] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [rendered, setRendered] = useState<string | null>(null);

  useEffect(() => {
    // §20 untrusted input: pdf.js 6 has no eval path, the CSP has no 'unsafe-eval', and PDF scripting is not loaded.
    let alive = true;
    const task = pdfjs.getDocument({ url });
    task.promise.then((d) => alive && setDoc(d)).catch((e) => alive && setError(msg(e)));
    return () => {
      alive = false;
      task.destroy();
    };
  }, [url]);

  useEffect(() => {
    if (!doc || !canvas.current) return;
    let cancelled = false;
    let render: { cancel: () => void; promise: Promise<void> } | null = null;
    doc.getPage(pageNo).then((page) => {
      if (cancelled || !canvas.current || !holder.current) return;
      const s = (holder.current.clientWidth / page.getViewport({ scale: 1 }).width) * zoom;
      const vp = page.getViewport({ scale: s * window.devicePixelRatio });
      const c = canvas.current;
      c.width = vp.width;
      c.height = vp.height;
      c.style.width = `${vp.width / window.devicePixelRatio}px`;
      c.style.height = `${vp.height / window.devicePixelRatio}px`;
      setScale(s);
      render = page.render({ canvas: c, viewport: vp });
      render.promise.then(() => setRendered(`${pageNo}:${zoom}`)).catch((e) => {
        if (!cancelled && e?.name !== "RenderingCancelledException") setError(msg(e));
      });
    }).catch((e) => !cancelled && setError(msg(e)));
    return () => {
      cancelled = true;
      render?.cancel();
    };
  }, [doc, pageNo, zoom]);

  const b = cell?.provenance?.page === pageNo ? cell.provenance.bbox : null;
  useEffect(() => {
    if (b) box.current?.scrollIntoView({ block: "center", inline: "center" });
  }, [b, rendered]);

  return (
    <div className="review-pdf">
      <div className="pager">
        {pages.map((p) => (
          <button key={p} className={p === pageNo ? "on" : ""} onClick={() => setPageNo(p)}>page {p}</button>
        ))}
        <span className="spacer" />
        {onTeach && <button className={teaching ? "on" : ""} onClick={() => { setTeaching(!teaching); setDrag(null); }}
          title="teach by clicking (§16.4): draw a box around a value and say which field it is">Teach</button>}
        <button onClick={() => setZoom((z) => Math.max(0.5, z - 0.25))} title="zoom out">−</button>
        <span className="muted">{Math.round(zoom * 100)}%</span>
        <button onClick={() => setZoom((z) => Math.min(3, z + 0.25))} title="zoom in">+</button>
      </div>
      {error ? <p className="error">Cannot show the document: {error}</p> : (
        <div className="pdf-scroll" ref={holder}>
          <div className={`pdf-page${teaching ? " teaching" : ""}`} ref={pageDiv} data-state={rendered === `${pageNo}:${zoom}` ? "rendered" : "rendering"}
            onMouseDown={(e) => { if (!teaching) return; e.preventDefault(); const p = at(e); setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y, done: false }); }}
            onMouseMove={(e) => { if (teaching && drag && !drag.done) { const p = at(e); setDrag({ ...drag, x1: p.x, y1: p.y }); } }}
            onMouseUp={() => { if (teaching && drag && !drag.done) setDrag({ ...drag, done: true }); }}>
            <canvas ref={canvas} />
            {teaching && drag && (
              <div className="teach-box" style={{ left: Math.min(drag.x0, drag.x1), top: Math.min(drag.y0, drag.y1),
                width: Math.abs(drag.x1 - drag.x0), height: Math.abs(drag.y1 - drag.y0) }} />
            )}
            {teaching && drag?.done && (
              <div className="teach-pop" style={{ left: Math.min(drag.x0, drag.x1), top: Math.max(drag.y0, drag.y1) + 6 }}
                onMouseDown={(e) => e.stopPropagation()}>
                This is the{" "}
                <select value={teachField} onChange={(e) => setTeachField(e.target.value)}>
                  {TEACH_FIELDS.map((f) => <option key={f} value={f}>{f}</option>)}
                </select>{" "}
                <button onClick={async () => {
                  const box = { page: pageNo, x0: Math.min(drag.x0, drag.x1) / scale, top: Math.min(drag.y0, drag.y1) / scale,
                    x1: Math.max(drag.x0, drag.x1) / scale, bottom: Math.max(drag.y0, drag.y1) / scale };
                  await onTeach!(box, teachField);
                  setDrag(null);
                }}>Assign</button>{" "}
                <button onClick={() => setDrag(null)}>Cancel</button>
              </div>
            )}
            {b && (
              <div ref={box} className="evidence" style={{
                left: b.x0 * scale - 2, top: b.top * scale - 2,
                width: (b.x1 - b.x0) * scale + 4, height: (b.bottom - b.top) * scale + 4,
              }} />
            )}
          </div>
        </div>
      )}
      {cell && <Evidence cell={cell} />}
    </div>
  );
}

function Evidence({ cell }: { cell: Cell }) {
  const p = cell.provenance;
  return (
    <div className="evidence-info">
      <span><b>raw</b> {cell.raw ?? "—"}</span>
      <span><b>value</b> {show(cell) || "—"}</span>
      <span><b>rule</b> {cell.rule ?? "—"}</span>
      <span><b>source</b> {p ? `${p.method}${p.page ? `, page ${p.page}` : ""}` : "none"}</span>
      {cell.edit && cell.edit.source === "llm" && (
        <span className="llm-tag">
          from LLM proposal #{cell.edit.llm_job_id}, applied by {cell.edit.editor}{cell.edit.original_raw != null ? `, was “${cell.edit.original_raw}”` : ""}
        </span>
      )}
      {cell.edit && cell.edit.source !== "llm" && (
        <span className="edited">
          <b>edited</b> by {cell.edit.editor}, was “{cell.edit.original_raw ?? ""}”{cell.edit.reason ? ` (${cell.edit.reason})` : ""}
        </span>
      )}
      {cell.problems.map((x) => <span key={x.code} className="error">{x.code}: {x.detail}</span>)}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------
// Review screen
// ---------------------------------------------------------------------------------------------------------------

const features = tableFeatures({});
const col = createColumnHelper<typeof features, Line>();
const PREFERRED = ["productCode", "description", "colour", "size", "quantity", "uom", "unitPrice", "priceUom", "amount",
  "printedPackQty", "printedPackageCount", "rowTotal", "lineDeliveryDate", "barcode", "notes"];

export default function Review({ id, initialKey }: { id: number; initialKey: string | null }) {
  const [doc, setDoc] = useState<DocumentSummary | null>(null);
  const [order, setOrder] = useState<Order | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [viewing, setViewing] = useState<number | null>(null); // an older revision, read-only
  const [error, setError] = useState<string | null>(null);
  const [sel, setSel] = useState<Sel | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // text being typed
  const [pageNo, setPageNo] = useState(1);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [bulk, setBulk] = useState<{ field: string; from: string; to: string; keys: string[] } | null>(null);
  const [historyKey, setHistoryKey] = useState(0);
  const [taught, setTaught] = useState<string | null>(null);
  const grid = useRef<HTMLDivElement>(null);

  const load = useCallback(async (eid: number | null = null) => {
    try {
      const [d, o] = await Promise.all([api.document(id), api.order(id, eid)]);
      setDoc(d);
      setOrder(o);
      setError(null);
      return o;
    } catch (e) {
      setError(msg(e));
      return null;
    }
  }, [id]);

  useEffect(() => {
    api.health().then(setHealth).catch(() => undefined);
    load().then((o) => {
      if (!o || !initialKey) return;
      const m = initialKey.match(/^line (\d+) (\w+)$/);
      const s: Sel | null = m
        ? (() => { const ln = o.lines.find((l) => l.line_no === Number(m[1])); return ln?.key ? { kind: "line", key: ln.key, field: m[2] } : null; })()
        : { kind: "header", field: initialKey };
      if (s) setSel(s);
    });
  }, [load, initialKey]);

  const cellOf = useCallback((s: Sel | null): Cell | undefined => {
    if (!order || !s) return undefined;
    if (s.kind === "header") return order.header.cells[s.field];
    return order.lines.find((l) => l.key === s.key)?.cells[s.field];
  }, [order]);
  const selected = cellOf(sel);
  useEffect(() => {
    const p = selected?.provenance?.page;
    if (p) setPageNo(p);
  }, [selected]);

  const fields = useMemo(() => {
    if (!order) return [];
    const present = new Set(order.lines.flatMap((l) => Object.keys(l.cells)).filter((f) => f !== "baseQuantity"));
    return [...PREFERRED.filter((f) => present.has(f)), ...[...present].filter((f) => !PREFERRED.includes(f)).sort()];
  }, [order]);

  const editable = !!order && !!doc && order.is_current && order.correctable && EDITABLE_DOC.has(doc.status) && viewing === null;

  const send = async (changes: Change[], why = reason) => {
    if (!order) return null;
    setBusy(true);
    setError(null);
    try {
      const o = await api.correct(id, order.extraction_id, changes, why);
      setOrder(o);
      setDoc(await api.document(id));
      setHistoryKey((k) => k + 1);
      return o;
    } catch (e) {
      setError(msg(e));
      return null;
    } finally {
      setBusy(false);
    }
  };

  const commit = async (text: string) => {
    if (!sel || !order) return;
    const before = cellOf(sel);
    setEditing(null);
    const value = text.trim() === "" ? null : text;
    if ((before ? editText(before) : "") === (value ?? "")) return;
    const ch: Change = sel.kind === "header"
      ? { op: "setHeader", field: sel.field, value }
      : { op: "setLine", line: sel.key, field: sel.field, value };
    const o = await send([ch]);
    // §16.3: offer to apply the same correction to other rows that had the same original text
    if (o && sel.kind === "line" && DICT.has(sel.field) && before && value) {
      const from = before.edit ? before.edit.original_raw : before.raw;
      if (from) {
        const keys = o.lines.filter((l) => l.key !== sel.key && l.key && !l.cells[sel.field]?.edit
          && l.cells[sel.field]?.raw === from).map((l) => l.key as string);
        setBulk(keys.length ? { field: sel.field, from, to: value, keys } : null);
      }
    }
    grid.current?.focus();
  };

  const applyBulk = async () => {
    if (!bulk) return;
    await send(bulk.keys.map((k) => ({ op: "setLine", line: k, field: bulk.field, value: bulk.to })),
      reason || `same correction as another row (${bulk.from} → ${bulk.to})`);
    setBulk(null);
  };

  const addLine = async (after: string | null) => {
    const why = window.prompt("Reason for adding a line (kept in the history):", reason);
    if (why === null) return;
    const o = await send([{ op: "addLine", after }], why);
    const added = o?.lines.find((l) => l.key && !order?.lines.some((x) => x.key === l.key));
    if (added?.key) setSel({ kind: "line", key: added.key, field: fields[0] ?? "productCode" });
  };
  const deleteLine = async (ln: Line) => {
    if (!ln.key) return;
    const why = window.prompt(`Delete line ${ln.line_no}? Reason (kept in the history):`, reason);
    if (why === null) return;
    await send([{ op: "deleteLine", line: ln.key }], why);
    setSel(null);
  };

  const acknowledge = async (i: Issue) => {
    const why = window.prompt(`${i.code}: ${i.message}

What did you check on the document? (kept in the history)`, reason);
    if (!why) return;
    await send([{ op: "ackIssue", field: i.code }], why);
  };

  // §16.4: the box's text becomes the field's value here (a recorded correction) and a profile suggestion.
  const teach = async (box: TeachBox, field: string) => {
    if (!order) return;
    setBusy(true);
    setError(null);
    setTaught(null);
    try {
      const r = await api.teach(id, order.extraction_id, field, box, reason || null);
      await load();
      setSel({ kind: "header", field });
      setHistoryKey((k) => k + 1);
      setTaught((r.revision ? `${field} set from the document. ` : `${field} is not read by this profile version yet, so this order was not changed. `)
        + `Suggestion #${r.suggestion.id} for the profile: ${r.suggestion.description} (an administrator decides under Customers).`);
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(false);
    }
  };

  const decide = async (kind: "approve" | "reject") => {
    if (!order) return;
    const blocking = order.issues.filter((i) => i.blocking);
    let why: string | null = null;
    if (kind === "reject") {
      why = window.prompt("Reason for rejecting this order:");
      if (!why) return;
    } else if (blocking.length) {
      why = window.prompt(`${blocking.length} blocking issue(s) are open. Approving overrides them and is recorded. Reason:`);
      if (!why) return;
    } else if (!window.confirm(`Approve this order (${order.lines.length} lines)? Approved orders cannot be changed.`)) {
      return;
    }
    setBusy(true);
    try {
      const o = kind === "approve" ? await api.approve(id, order.extraction_id, why) : await api.reject(id, order.extraction_id, why ?? "");
      setOrder(o);
      setDoc(await api.document(id));
      setHistoryKey((k) => k + 1);
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(false);
    }
  };

  // keyboard navigation over the line grid (Excel-like)
  const onGridKey = (e: React.KeyboardEvent) => {
    if (!order || editing !== null) return;
    const rows = order.lines;
    const cur = sel?.kind === "line" ? sel : null;
    let r = cur ? rows.findIndex((l) => l.key === cur.key) : 0;
    let c = cur ? fields.indexOf(cur.field) : 0;
    const move = (dr: number, dc: number) => {
      r = Math.max(0, Math.min(rows.length - 1, r + dr));
      c = Math.max(0, Math.min(fields.length - 1, c + dc));
      const key = rows[r]?.key;
      if (key) setSel({ kind: "line", key, field: fields[c] });
      e.preventDefault();
    };
    switch (e.key) {
      case "ArrowDown": return move(1, 0);
      case "ArrowUp": return move(-1, 0);
      case "ArrowRight": return move(0, 1);
      case "ArrowLeft": return move(0, -1);
      case "Tab": return move(0, e.shiftKey ? -1 : 1);
      case "Enter":
      case "F2":
        if (editable && cur) { setEditing(editText(cellOf(cur))); e.preventDefault(); }
        return;
      case "Delete":
        if (editable && cur) { setEditing(""); e.preventDefault(); }
        return;
      default:
        if (editable && cur && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
          setEditing(e.key);
          e.preventDefault();
        }
    }
  };

  const issuesByLine = useMemo(() => {
    const m = new Map<number, Issue[]>();
    for (const i of order?.issues ?? []) if (i.line_no !== null) m.set(i.line_no, [...(m.get(i.line_no) ?? []), i]);
    for (const r of order?.reconciliation ?? []) for (const n of r.lines) if (!m.has(n)) m.set(n, []);
    return m;
  }, [order]);

  const columns = useMemo(() => [
    col.display({ id: "_no", header: "#", cell: (ctx) => ctx.row.original.line_no }),
    ...fields.map((f) => col.display({
      id: f,
      header: f,
      cell: (ctx) => {
        const ln = ctx.row.original;
        const c = ln.cells[f];
        const s: Sel | null = ln.key ? { kind: "line", key: ln.key, field: f } : null;
        const on = selId(s) === selId(sel);
        if (on && editing !== null) {
          return <Editor initial={editing} field={f} onCommit={commit} onCancel={() => { setEditing(null); grid.current?.focus(); }} />;
        }
        return (
          <div className={`gc${on ? " picked" : ""}${c?.problems.length ? " cell-problem" : ""}${c?.edit ? " edited" : ""}`}
            onClick={() => { if (s) setSel(s); grid.current?.focus({ preventScroll: true }); }} onDoubleClick={() => { if (s && editable) { setSel(s); setEditing(editText(c)); } }}
            title={c ? `raw: ${c.raw ?? ""}\nrule: ${c.rule ?? ""}${c.edit ? `\nedited by ${c.edit.editor}, was "${c.edit.original_raw ?? ""}"` : ""}` : ""}>
            {show(c)}
          </div>
        );
      },
    })),
    col.display({ id: "_sku", header: "SKU", cell: (ctx) => {
      const ln = ctx.row.original;
      const bad = (issuesByLine.get(ln.line_no) ?? []).some((i) => i.code.startsWith("SKU_") || i.code === "OCR_SKU_NOT_VERIFIED");
      return <span className={`ro${bad ? " bad" : ""}`} title="derived from the fields; not editable">{ln.sku_key ?? "—"}</span>;
    } }),
    col.display({ id: "_base", header: "Base qty", cell: (ctx) => {
      const ln = ctx.row.original;
      const t = ln.conversion;
      const path = t ? t.steps.map((s) => `${s.from_uom} → ${s.to_uom} ×${s.factor} (${s.source})`).join("\n") : "no conversion";
      return <span className="ro num" title={`converted, read-only (§12.8)\n${path}`}>{ln.base_quantity ?? ""} {ln.base_uom ?? ""}</span>;
    } }),
    col.display({ id: "_issues", header: "Issues", cell: (ctx) => {
      const list = issuesByLine.get(ctx.row.original.line_no) ?? [];
      const blk = list.filter((i) => i.blocking).length;
      return list.length ? <span className={blk ? "tag bad" : "tag warn"} title={list.map((i) => `${i.code}: ${i.message}`).join("\n")}>{list.length}</span> : null;
    } }),
    col.display({ id: "_act", header: "", cell: (ctx) => editable ? (
      <span className="row-actions">
        <button title="add a line below" onClick={() => addLine(ctx.row.original.key)}>+</button>
        <button title="delete this line" onClick={() => deleteLine(ctx.row.original)}>×</button>
      </span>
    ) : null }),
  ], [fields, sel, editing, editable, issuesByLine]);
  const table = useTable({ features, columns, data: order?.lines ?? [] });

  if (!order || !doc) return <section>{error ?? "Loading…"}</section>;
  const blocking = order.issues.filter((i) => i.blocking);
  const headerFields = [...new Set([...Object.keys(order.header.cells),
    ...order.issues.filter((i) => i.code === "REQUIRED_FIELD_MISSING" && i.field).map((i) => i.field as string)])];
  const pickIssue = (i: Issue) => {
    if (i.line_no !== null) {
      const ln = order.lines.find((l) => l.line_no === i.line_no);
      if (ln?.key) setSel({ kind: "line", key: ln.key, field: i.field && fields.includes(i.field) ? i.field : fields[0] });
    } else if (i.field) {
      setSel({ kind: "header", field: i.field });
    }
  };

  return (
    <>
      <div className="review-top">
        <a href={`#/documents/${id}`}>← {doc.original_name}</a>
        <span className={`status s-${doc.status}`}>{doc.status.replace("_", " ")}</span>
        <span className="muted">{doc.customer_code} v{doc.profile_version}{doc.test_mode ? " · test mode (cannot be approved)" : ""}</span>
        <span className="spacer" />
        {editable && <>
          <input className="reason" placeholder="reason for the next changes (optional)" value={reason} onChange={(e) => setReason(e.target.value)} />
          <button onClick={() => decide("reject")} disabled={busy}>Reject…</button>
          <button className="primary" onClick={() => decide("approve")}
            disabled={busy || doc.test_mode || (blocking.length > 0 && !health?.allow_blocking_override)}
            title={doc.test_mode ? "test-mode results cannot be approved" : blocking.length ? (health?.allow_blocking_override ? "approve with override (reason needed)" : "fix the blocking issues first") : ""}>
            {blocking.length && health?.allow_blocking_override ? "Approve with override…" : "Approve"}
          </button>
        </>}
      </div>
      <Banner order={order} />
      {order.decision && (
        <p className={order.decision.decision === "approved" ? "ok-text" : "error"}>
          {order.decision.decision === "approved" ? "Approved" : "Rejected"} by {order.decision.actor} {new Date(order.decision.at).toLocaleString()}
          {order.decision.reason ? `: ${order.decision.reason}` : ""}
          {order.decision.overridden_issues.length > 0 && ` (overrode ${order.decision.overridden_issues.map((i) => i.code).join(", ")})`}
        </p>
      )}
      {!order.correctable && EDITABLE_DOC.has(doc.status) && <p className="error">This extraction was made before corrections were supported. Reprocess the document to review it.</p>}
      {viewing !== null && <p className="warn-text">Viewing an earlier revision (read-only). <button onClick={() => { setViewing(null); load(); }}>Back to current</button></p>}
      {error && <p className="error">{error}</p>}
      {taught && <p className="ok-text">{taught}</p>}
      {bulk && (
        <p className="bulk">
          {bulk.keys.length} other row(s) also have “{bulk.from}” in {bulk.field}.{" "}
          <button onClick={applyBulk} disabled={busy}>Change them to “{bulk.to}” too</button>{" "}
          <button onClick={() => setBulk(null)}>No</button>
        </p>
      )}
      <div className="review">
        <PdfView url={api.fileUrl(id)} pages={order.pages.map((p) => p.page_no)} pageNo={pageNo} setPageNo={setPageNo} cell={selected}
          onTeach={editable ? teach : undefined} />
        <div className="review-data">
          <section>
            <h3>Header</h3>
            <table className="narrow header-grid"><tbody>
              {headerFields.map((k) => {
                const c = order.header.cells[k];
                const s: Sel = { kind: "header", field: k };
                const on = selId(s) === selId(sel);
                return (
                  <tr key={k}><th>{k}</th><td>
                    {on && editing !== null
                      ? <Editor initial={editing} field={k} onCommit={commit} onCancel={() => setEditing(null)} />
                      : <div className={`gc${on ? " picked" : ""}${c?.problems.length ? " cell-problem" : ""}${c?.edit ? " edited" : ""}`}
                        onClick={() => setSel(s)} onDoubleClick={() => { if (editable) { setSel(s); setEditing(editText(c)); } }}>
                        {show(c) || <span className="muted">missing</span>}
                      </div>}
                  </td><td>{editable && !(on && editing !== null) && <button className="small" onClick={() => { setSel(s); setEditing(editText(c)); }}>edit</button>}</td></tr>
                );
              })}
            </tbody></table>
          </section>
          <section>
            <h3>Lines ({order.lines.length}) {editable && <button className="small" onClick={() => addLine(null)}>+ add line</button>}</h3>
            <p className="muted small">Click a value to see its source. {editable ? "Type, Enter or double-click to edit; arrows and Tab move; Esc cancels. " : ""}SKU and base quantity are derived and read-only.</p>
            <div className="grid-wrap" tabIndex={0} ref={grid} onKeyDown={onGridKey}>
              <table className="grid">
                <thead>
                  {table.getHeaderGroups().map((hg) => (
                    <tr key={hg.id}>{hg.headers.map((h) => <th key={h.id}>{flexRender(h.column.columnDef.header, h.getContext())}</th>)}</tr>
                  ))}
                </thead>
                <tbody>
                  {table.getRowModel().rows.map((r) => (
                    <tr key={r.id} className={(issuesByLine.get(r.original.line_no) ?? []).some((i) => i.blocking) ? "blocking" : ""}>
                      {r.getAllCells().map((c) => <td key={c.id}>{flexRender(c.column.columnDef.cell, c.getContext())}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
          <section>
            <h3>Issues ({order.issues.length}, {blocking.length} blocking)</h3>
            {order.issues.length === 0 ? <p className="ok-text">No issues.</p> : (
              <table className="issues"><tbody>
                {order.issues.map((i, n) => (
                  <tr key={n} className={i.blocking ? "blocking" : ""} onClick={() => pickIssue(i)}>
                    <td>{i.blocking ? "blocking" : i.severity}</td><td>{i.code}</td>
                    <td>{i.line_no !== null ? `line ${i.line_no}` : ""}{i.field ? ` ${i.field}` : ""}</td>
                    <td>{i.message}{i.recommended_action && <div className="muted small">{i.recommended_action}</div>}
                      {llmOn(health) && viewing === null && <ExplainIssue key={`${order.extraction_id}-${i.seq}`} docId={id} revision={order.extraction_id} issue={i} />}</td>
                    <td>{editable && i.blocking && ACKNOWLEDGEABLE.has(i.code) && (
                      <button className="small" onClick={(e) => { e.stopPropagation(); acknowledge(i); }}
                        title="after checking the document (and adding or correcting lines if needed)">Checked…</button>
                    )}</td>
                  </tr>
                ))}
              </tbody></table>
            )}
          </section>
          {llmOn(health) && viewing === null && (
            <ProposalPanel docId={id} order={order} editable={editable} pageNo={pageNo}
              onApplied={(o) => { setOrder(o); setSel(null); setHistoryKey((k) => k + 1); }} />
          )}
          <History key={historyKey} id={id} current={order.extraction_id}
            onView={async (eid, isCurrent) => { setViewing(isCurrent ? null : eid); setSel(null); await load(isCurrent ? null : eid); }} />
        </div>
      </div>
    </>
  );
}

function Editor({ initial, field, onCommit, onCancel }: {
  initial: string; field: string; onCommit: (v: string) => void; onCancel: () => void;
}) {
  const [v, setV] = useState(initial);
  const done = useRef(false);
  const finish = (f: () => void) => { if (!done.current) { done.current = true; f(); } };
  return (
    <input className="cell-editor" autoFocus value={v} placeholder={hint(field)} title={hint(field)}
      onChange={(e) => setV(e.target.value)}
      onFocus={(e) => { if (initial.length > 1) e.target.select(); }}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); e.stopPropagation(); finish(() => onCommit(v)); }
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(onCancel); }
      }}
      onBlur={() => finish(onCancel)} />
  );
}

function Banner({ order }: { order: Order }) {
  if (!order.reconciliation.length) return null;
  const sym = { ok: "✓", mismatch: "✗", notEvaluated: "?" } as const;
  return (
    <div className="banner">
      {order.reconciliation.map((r) => (
        <span key={r.check + r.label} className={`recon r-${r.status}`} title={r.lines.length ? `lines ${r.lines.join(", ")}` : ""}>
          {r.label}: {r.detail} {sym[r.status]}
        </span>
      ))}
    </div>
  );
}

function History({ id, current, onView }: { id: number; current: number; onView: (eid: number, isCurrent: boolean) => void }) {
  const [revs, setRevs] = useState<Revision[]>([]);
  const [corr, setCorr] = useState<Correction[]>([]);
  useEffect(() => {
    api.revisions(id).then(setRevs).catch(() => undefined);
    api.corrections(id).then(setCorr).catch(() => undefined);
  }, [id]);
  return (
    <section>
      <details>
        <summary>History: {revs.length} revision(s), {corr.length} correction(s)</summary>
        <table className="audit"><thead><tr><th>When</th><th>Who</th><th>Change</th><th>Reason</th><th>Revision</th></tr></thead>
          <tbody>
            {corr.map((c) => (
              <tr key={c.id}>
                <td>{new Date(c.at).toLocaleString()}</td><td>{c.actor}</td>
                <td>{c.op === "setLine" ? `line ${c.line_key} ${c.field}: “${c.old_raw ?? ""}” → “${c.new_raw ?? ""}”`
                  : c.op === "setHeader" ? `${c.field}: “${c.old_raw ?? ""}” → “${c.new_raw ?? ""}”`
                  : c.op === "addLine" ? `added line ${c.line_key}${c.after_key ? ` after ${c.after_key}` : ""}`
                  : c.op === "ackIssue" ? `acknowledged ${c.field}`
                  : `deleted line ${c.line_key}`}</td>
                <td>{c.source === "llm" && <span className="llm-tag">LLM #{c.llm_job_id}</span>} {c.reason ?? ""}</td><td>{c.result_extraction_id}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="muted small">Revisions:{" "}
          {revs.map((r) => (
            <button key={r.id} className={`small${r.id === current ? " on" : ""}`} onClick={() => onView(r.id, r.is_current)}
              title={`${r.kind}, ${r.line_count} lines, ${r.blocking_count} blocking`}>
              {r.id}{r.kind === "process" ? " (read)" : ""}{r.is_current ? " ●" : ""}
            </button>
          ))}
        </p>
      </details>
    </section>
  );
}
