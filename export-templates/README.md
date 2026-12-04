# Export templates (§18)

Every `*.json` file here is imported on server start as an export template (validated against the schema at
`GET /api/v1/export-templates/schema`). A file whose exact content is already stored is skipped; changed content
becomes a new version and retires the earlier versions of that name. Templates can also be added in the web UI.

Both files are **synthetic examples**; the real ERP and warehouse layouts are open business decisions (§27).
