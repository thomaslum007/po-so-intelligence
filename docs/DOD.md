# MVP Definition of Done (§26): status at the end of Phase 7, 2026-12-04

For the project owner deciding whether the MVP can go into use. "Met" means shown by automated tests on synthetic
data (and on the real Globex benchmark where noted); evidence per item is in
`reports/phase-7-acceptance.md` and `SECURITY.md`.

| §26 item | Status | Notes |
|---|---|---|
| Installs and runs on the target Windows PC; works offline | **Met, manual check open** | Built and run on the target PC throughout (user-level install, `INSTALL.md`). Offline flow tested automatically; the manual network-off checklist (INSTALL §5) has not been run yet |
| Profiles: create, test, version, approve, roll back; layouts A–D supported | **Partly met** | Lifecycle, versioning, regression gate and rollback met. Layouts A and D implemented; **B (size matrix) and C (grouped) are not**: they block with `LAYOUT_NOT_IMPLEMENTED` instead of guessing. No current customer sample uses them |
| Product master with pack hierarchy, sellable UOMs and customer overrides | Met | Versioned, effective-dated, validated on import |
| Text-based and scanned POs processed, including multi-page tables | **Partly met** | Text-based and multi-page met. Scanned: works on synthetic scans with RapidOCR/Tesseract; **no real scanned customer PO tested**; OCR engine decision (ADR-004) still proposed |
| Header fields extracted, normalized or flagged; delivery terms handled | Met | Ambiguous dates and non-date terms raise issues; blocking vs warning is a profile policy (§27 #10) |
| All line items extracted with product, colour, size, quantity and UOM | Met for layouts A and D | Quantity and UOM always as a pair; missing values are issues |
| Every cell has evidence; clicking highlights the source | Met | Click-to-highlight checked in the running app (no automated browser test) |
| Arithmetic, totals and master-data checks run and block approval when failing | Met | |
| Wrong-column quantity in the Globex benchmark is caught | Met | |
| UOM conversion with all output and rounding policies; snapshots at approval | Met | Exact arithmetic; non-whole results are never rounded silently |
| Reviewer can correct, bulk-correct, teach-by-click and approve | Met | |
| Template-driven export to XLSX/CSV/JSON; approved data only by default | Met | Real ERP/warehouse layouts not known yet (§27 #5); seed templates are examples |
| Corrections recorded; suggestions controlled, regression-tested, never auto-applied | Met | |
| Golden-corpus accuracy reported per customer and field against targets (§2.2) | **Not met** | The scoring tool exists (`po score`) and Phase 0 scored 5 real POs against **draft** truth files. Verified truth files for 3–4 customers × ~10 POs are needed from the business; until then no accuracy figure can be claimed against §2.2 |
| Prompt-injection and security tests documented | Met | `SECURITY.md`; real-model injection run on a synthetic PO only |
| Backup/restore tested | Met | Automated round trip; operator runs backups (not scheduled by the app) |
| Known limitations disclosed | Met | Below |

## Known limitations

1. **No logins, roles or separation of duties.** Anyone with access to the Windows account can approve orders and
   change profiles. The audit log records actions, not people. Who may override blocking issues is §27 #11.
   Do not expose the app on the network.
2. **Layouts B (size matrix) and C (grouped) are not implemented.** Such POs are blocked, not misread.
3. **Scanned POs are unproven on real documents.** OCR is off by default; OCR'd SKUs must match master data before
   approval. OCR and the LLM together exceed the PC's 16 GB RAM.
4. **Accuracy is not yet measured against verified truth** (see above). The benchmark set is 5 real POs from 4
   customers plus synthetic data.
5. **Local LLM is slow and only advisory:** 25–120 s per page on CPU, sometimes wrong; its values are checked against
   the page and never applied without a reviewer. It was run on real POs only once (Globex); bootstrapping on real
   samples is untested.
6. **LLM jobs and regression runs are not under the task timeout** (bounded by the per-call LLM timeout and corpus
   size); a stuck one occupies the single worker until it ends or the server restarts.
7. **One worker, one PC:** documents are processed one at a time. Not a multi-user server.
8. **Backups and the data directory are not encrypted** and backups are not scheduled; rely on Windows/BitLocker and
   an operator routine.
9. **Retention is report-only** until the retention period (§27 #13) is decided.
10. **§27 business decisions are open:** each is configuration with a safe default that raises an issue rather than
    assuming an answer.
11. **Python 3.14** is used (ADR-002); some optional OCR dependencies lag new Python versions.
