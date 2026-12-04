"""Command-line entry point. Phase 0 grows this into `po extract` / `po score` / `po bench-ocr`."""

from __future__ import annotations

import argparse
import sys

from po_core.profiles.loader import load_profile, write_schema


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="po", description="PO/SO Intelligence core tools")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("schema", help="write the profile JSON Schema")
    s.add_argument("out")

    v = sub.add_parser("validate-profile", help="validate a customer profile JSON file")
    v.add_argument("path")

    w = sub.add_parser("words", help="dump words/rows from a PDF text layer (debugging step 0.6)")
    w.add_argument("pdf")
    w.add_argument("--json", dest="json_out", help="write the full ParsedDocument as JSON to this file")
    w.add_argument("--positions", action="store_true", help="show x-ranges of each word")

    x = sub.add_parser("extract", help="run the deterministic pipeline on a PO (test mode)")
    x.add_argument("pdf")
    x.add_argument("--profile", required=True)
    x.add_argument("--master", help="master data JSON (MasterData model)")
    x.add_argument("--json", dest="json_out", help="write the full Order as JSON to this file")

    sc = sub.add_parser("score", help="score extraction against <name>.truth.json files in a folder")
    sc.add_argument("folder")
    sc.add_argument("--profile", required=True)
    sc.add_argument("--master", help="master data JSON")
    sc.add_argument("--out", help="write the markdown report to this file")

    tt = sub.add_parser("truth-template", help="write a DRAFT truth file pre-filled from extraction (verify by hand!)")
    tt.add_argument("pdf")
    tt.add_argument("--profile", required=True)

    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # PO text contains №, ：, ※, ±
    if args.cmd == "schema":
        write_schema(args.out)
        print(f"wrote {args.out}")
    elif args.cmd == "validate-profile":
        p = load_profile(args.path)
        print(f"OK: {p.customer_code} v{p.profile_version} ({p.status}), layout {p.line_table.layout}, "
              f"{len(p.validation.checks)} checks")
    elif args.cmd == "words":
        _words(args.pdf, args.json_out, args.positions)
    elif args.cmd == "extract":
        _extract(args.pdf, args.profile, args.master, args.json_out)
    elif args.cmd == "score":
        return _score(args.folder, args.profile, args.master, args.out)
    elif args.cmd == "truth-template":
        _truth_template(args.pdf, args.profile)
    return 0


def _load_master(master_path: str | None):
    from pathlib import Path

    from po_core.uom.masterdata import MasterData

    return MasterData.model_validate_json(Path(master_path).read_text(encoding="utf-8")) if master_path else None


def _score(folder: str, profile_path: str, master_path: str | None, out: str | None) -> int:
    from pathlib import Path

    from po_core.pipeline import process
    from po_core.scoring import TRUTH_SUFFIX, load_truth, report_markdown, score

    profile = load_profile(profile_path)
    master = _load_master(master_path)
    scores = []
    for truth_path in sorted(Path(folder).glob(f"*{TRUTH_SUFFIX}")):
        truth = load_truth(truth_path)
        pdf = truth_path.with_name(truth.document)
        if not pdf.exists():
            print(f"missing document for {truth_path.name}: {truth.document}")
            continue
        scores.append(score(process(pdf, profile, master, test_mode=True), truth))
    if not scores:
        print(f"no *{TRUTH_SUFFIX} files in {folder}")
        return 1
    md = report_markdown(scores, f"Accuracy report: {profile.customer_code} profile v{profile.profile_version}")
    print(md)
    if out:
        Path(out).write_text(md, encoding="utf-8")
    return 0


def _truth_template(pdf: str, profile_path: str) -> None:
    import json
    from pathlib import Path

    from po_core.pipeline import process
    from po_core.scoring import TRUTH_SUFFIX

    order = process(pdf, load_profile(profile_path), None, test_mode=True)

    def s(v) -> str | None:
        return None if v is None else (v.isoformat() if hasattr(v, "isoformat") else str(v))

    header = {k: s(c.value) for k, c in order.header.cells.items()}
    header["deliveryType"] = s(order.header.delivery_type)
    header["deliveryTerm"] = order.header.delivery_term
    lines = [{"productCode": s(ln.value("productCode")), "colour": s(ln.value("colour")),
              "size": s(ln.value("size")), "quantity": s(ln.ordered_quantity), "uom": ln.ordered_uom,
              "unitPrice": s(ln.value("unitPrice"))} for ln in order.lines]
    truth = {"document": Path(pdf).name, "customer": order.customer_code, "status": "draft",
             "labelledBy": "system-prefill: EVERY VALUE MUST BE CHECKED AGAINST THE PDF BY A PERSON",
             "notes": "Pre-filled from extraction. Correct wrong values, set undecided ones to null, "
                      "add missed lines, then set status to verified and verifiedBy.",
             "header": header, "lines": lines, "unresolved": [i.message for i in order.issues
                                                                if i.code == "ROWS_AFTER_TOTAL"]}
    out = Path(pdf).with_name(Path(pdf).stem + TRUTH_SUFFIX)
    if out.exists():
        raise SystemExit(f"{out} already exists; not overwriting")
    out.write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote DRAFT {out} ({len(lines)} lines). Verify every value against the PDF.")


def _extract(pdf: str, profile_path: str, master_path: str | None, json_out: str | None) -> None:
    from pathlib import Path

    from po_core.pipeline import process
    from po_core.uom.masterdata import MasterData

    profile = load_profile(profile_path)
    master = MasterData.model_validate_json(Path(master_path).read_text(encoding="utf-8")) if master_path else None
    order = process(pdf, profile, master, test_mode=True)

    print(f"{Path(pdf).name}  customer={order.customer_code}  profile v{order.profile_version} ({order.profile_status})"
          "  [TEST MODE]")
    print("\nHEADER")
    for k, c in order.header.cells.items():
        raw = (c.raw or "").replace("\n", " / ")
        val = str(c.value).replace("\n", " / ") if c.value is not None else "—"
        print(f"  {k:22} {raw!r:50} -> {val}")
    if order.header.delivery_type or order.header.delivery_term:
        print(f"  {'(delivery type/term)':22} {order.header.delivery_type} / {order.header.delivery_term}")

    for g in order.product_groups:
        print(f"\nGROUP {g.id} {g.product_code}: {g.description}")
    print(f"\nLINES ({len(order.lines)})")
    print(f"  {'#':>2} {'code':8} {'col':6} {'size':4} {'qty':>7} {'uom':7} {'base':>9} {'pk':>3} {'ctn':>4} "
          f"{'price':>8} {'amount':>10} grp")
    for ln in order.lines:
        def v(f: str, ln=ln) -> str:
            val = ln.value(f)
            return "" if val is None else str(val)
        base = f"{ln.base_quantity} {ln.base_uom}" if ln.base_quantity is not None else ""
        print(f"  {ln.line_no:>2} {v('productCode'):8} {v('colour'):6} {v('size'):4} {v('quantity'):>7} "
              f"{(ln.ordered_uom or '?' + (ln.get('uom').raw if ln.get('uom') else '')):7} {base:>9} "
              f"{v('printedPackQty'):>3} {v('printedPackageCount'):>4} {v('unitPrice'):>8} {v('amount'):>10} "
              f"{ln.product_group_id or ''}")
    for c in order.comments:
        print(f"  comment: {c.raw}")

    print(f"\nISSUES ({len(order.issues)}, blocking {sum(i.blocking for i in order.issues)})")
    for i in order.issues:
        flag = "BLOCK" if i.blocking else i.severity.upper()
        where = f"line {i.line_no}" if i.line_no else (i.field or "")
        print(f"  [{flag:7}] {i.code:30} {where:14} {i.message}")
    if json_out:
        Path(json_out).write_text(order.model_dump_json(indent=1), encoding="utf-8")
        print(f"\nwrote {json_out}")


def _words(pdf: str, json_out: str | None, positions: bool) -> None:
    from pathlib import Path

    from po_core.documents import PdfPlumberParser, cluster_rows

    doc = PdfPlumberParser().parse(pdf)
    print(f"{doc.source_name}  sha256={doc.sha256[:16]}…  {doc.parser}  pages={len(doc.pages)}")
    for page in doc.pages:
        print(f"\n--- page {page.number}  {page.width:.0f}x{page.height:.0f}pt  words={len(page.words)}  "
              f"rules={len(page.rules)}  text layer={page.text_layer} {page.text_layer_reasons or ''}")
        for row in cluster_rows(page.words):
            if positions:
                print(f"{row.top:6.1f} | " + "  ".join(f"{w.text}[{w.bbox.x0:.0f}-{w.bbox.x1:.0f}]" for w in row.words))
            else:
                print(f"{row.top:6.1f} | {row.text}")
    if json_out:
        Path(json_out).write_text(doc.model_dump_json(indent=1), encoding="utf-8")
        print(f"\nwrote {json_out}")


if __name__ == "__main__":
    sys.exit(main())
