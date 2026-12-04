# User guide

For the people who use PO/SO Intelligence day to day: **reviewers**, who check and approve orders, and
**administrators**, who look after customer profiles, master data and export templates. The app has no logins yet:
anyone at the PC can do both (see Known limitations in `DOD.md`).

The rule behind everything: the app reads the PO with fixed rules, checks it, and **never guesses**. Anything it is
unsure of becomes an issue for a person to decide. An order is exported only after a person approves it.

## Reviewer

### Upload and process

1. *Documents* → choose the customer, pick the PO file (PDF or a scan) → *Upload*.
2. The worker processes it in the background (seconds for a native PDF; a minute or more for a scan). The status
   changes to `pending_review` (no blocking issues) or `exception` (blocking issues to resolve).
3. *Test mode* processes a document with any profile version that is not retired (for trying out a draft); the
   result is marked as test and cannot be approved.

### Review and approve

Open *Review and approve* on the document.

- Left: the PO itself. Right: the header fields and the line grid. **Click any cell** to highlight where it was read
  on the page.
- The **reconciliation banner** compares the lines with the printed totals and line count. A mismatch blocks
  approval: something was misread, missed or read twice.
- **Issues** list everything the checks found. *Blocking* issues must be fixed before approval; warnings need a look.
  *Explain* (if the LLM is on) gives a plain-language explanation; it is advice only.
- **Correct** a cell by editing it. Every change is recorded with your reason; the original reading stays visible.
  When the same wrong value appears in other rows, the app offers to apply the same correction to them.
- **Add or delete lines** with `+` and `×` when the parser missed or invented a line.
- **LLM proposal** (if the LLM is on): the local model reads the page independently. Its values are only proposals;
  values not printed on the page are dropped; where it disagrees with the rules, approval is blocked until you
  decide. *Apply proposal* records its values as corrections marked "LLM".
- **Approve** when there are no blocking issues. Approval freezes the order, the unit conversions and the master-data
  version used. Later master-data changes do not change an approved order.
- **Reject…** with a reason if the document is not a valid order.

### Export

*Export* → choose a template → export the approved orders. Each export is logged and the file kept. Exports fail as a
whole, naming the line, if a quantity cannot be converted exactly under the template's rules: nothing half-done is
written.

## Administrator

### Customers and profiles

A **profile** tells the app how one customer's POs are laid out: where the header fields are, which columns hold
which data, the dictionaries (colours, sizes, units) and the policies (for example what to do with a zero quantity).

- *Customers & profiles* → *New customer*, then create the first profile version (form editor under *Policies and
  dictionaries*, or *JSON*).
- **Lifecycle:** draft → approved → retired (a draft is tried in test mode first). Approved versions never change; *New version from this…* makes
  an editable copy. *Roll back to this version* re-activates an earlier approved version.
- **Regression:** before approval a version is *Run against the corpus*: every document in the customer's
  regression corpus is re-read and compared with its approved result. Any difference must be explained before the
  version can be approved.
- **Suggestions:** corrections that reviewers repeat (for example the same dictionary fix) become suggestions. They
  are never applied automatically; approving one creates a new draft version.
- **Teach:** in the review screen, drag a box around a value the profile does not find; the app suggests a label or a
  region for the profile.
- **Draft a profile from samples** (LLM on): upload 2–5 sample POs of a new customer; the model drafts a profile.
  Treat it as a starting point: check it, test it and approve it like any other version.

### Master data

*Master data* → import the product workbook (format: `MASTER_DATA_FORMAT.md`). Each import is a new version, checked
for problems; *Activate* makes it the one used for new orders. *Customer pack overrides* record customer-specific
pack sizes. Invalid versions cannot be activated.

### Export templates

Templates (in `export-templates/`, imported on start) decide the columns, the file type (CSV, XLSX, JSON) and the
unit and rounding policy. Template versions are immutable like profiles.

### Audit

*Audit* lists every profile, master-data, approval, override and export action.

## Decisions the business still has to make (§27)

These are settings or profile entries; the app does not assume an answer. Until they are decided the related check
raises an issue instead of guessing: the SKU format, whether "case" and "carton" are the same, Japanese `LL` → `XL`,
zero-quantity and zero-price policies, whether non-date delivery terms block, who may override blocking issues,
which date is "required by", the export layouts per destination, and the retention period.
