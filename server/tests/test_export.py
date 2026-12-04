"""Phase 4: export templates and exports through the API (§18). Synthetic data only."""

from __future__ import annotations

import csv
import io
import os
import sqlite3

import pytest
import synthetic_master as sm
from conftest import H, run_worker, upload, write_po
from openpyxl import load_workbook
from test_review import correct, order, setup_customer

from po_server.db import connect

API = "/api/v1"


@pytest.fixture
def approved(client, settings, tmp_path, po_pdf):
    setup_customer(client, tmp_path)
    d = upload(client, po_pdf, test_mode=False).json()
    run_worker(settings)
    rev = order(client, d["id"])["extraction_id"]
    assert client.post(f"{API}/documents/{d['id']}/approve", headers=H, json={"revision": rev}).status_code == 200
    return d["id"]


def templates(client):
    return {t["name"]: t for t in client.get(f"{API}/export-templates").json()}


def export(client, name, **body):
    return client.post(f"{API}/exports", headers=H, json={"template_id": templates(client)[name]["id"], **body})


def test_seed_templates_are_imported_once(client, settings):
    t = templates(client)
    assert {n: (x["version"], x["format"], x["source"]) for n, x in t.items()} == {
        "erp-order-lines": (1, "csv", "erp-order-lines.json"), "warehouse-packs": (1, "xlsx", "warehouse-packs.json")}
    from po_server.app import create_app

    create_app(settings)  # restart: unchanged files are not imported again
    assert len(client.get(f"{API}/export-templates", params={"include_retired": True}).json()) == 2


def test_approved_order_exports_to_csv_and_is_logged(client, settings, approved):
    r = export(client, "erp-order-lines")
    assert r.status_code == 201, r.text
    x = r.json()
    assert (x["document_ids"], x["row_count"], x["include_unapproved"], x["filter"]) == ([approved], 3, False, {})
    assert x["file_name"].startswith("erp-order-lines_v1_") and x["file_name"].endswith(".csv")
    f = client.get(f"{API}/exports/{x['id']}/file")
    assert f.headers["content-type"].startswith("text/csv") and "attachment" in f.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(f.content.decode("utf-8-sig"))))
    assert [(r["CustomerCode"], r["SKU"], r["Qty"], r["UOM"], r["OrderedQty"], r["OrderedUOM"], r["LineNo"])
            for r in rows] == [("TESTCO", "TC-100-S", "1200", "PCS", "1200", "PCS", "1"),
                               ("TESTCO", "TC-100-M", "800", "PCS", "800", "PCS", "2"),
                               ("TESTCO", "TC-200-L", "500", "PCS", "500", "PCS", "3")]
    assert rows[0]["SourceDocumentId"] == str(approved) and rows[0]["ApprovedBy"]
    # stored read-only, logged, and the log cannot be changed
    path = settings.data_dir / connect(settings.db_path).execute(
        "SELECT storage_path FROM exports").fetchone()[0]
    assert not os.access(path, os.W_OK)
    assert next(a["action"] for a in client.get(f"{API}/audit").json()) == "export.create"
    con = connect(settings.db_path)
    for sql in ("UPDATE exports SET row_count = 0", "DELETE FROM exports"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute(sql)


def test_largest_whole_pack_splits_rows_in_xlsx(client, approved):
    x = export(client, "warehouse-packs").json()
    ws = load_workbook(io.BytesIO(client.get(f"{API}/exports/{x['id']}/file").content)).active
    assert ws.title == "Pick list"
    got = [(row[3].value, row[5].value, row[6].value) for row in ws.iter_rows(min_row=2)]
    assert got == [("TC-100-S", 1, "CTN"), ("TC-100-S", 200, "PCS"), ("TC-100-M", 800, "PCS"),
                   ("TC-200-L", 500, "PCS")]
    assert x["row_count"] == 4


def test_export_uses_master_data_recorded_at_approval(client, tmp_path, approved):
    levels = [r if r[:3] != ("TC-100", "CTN", "PCS") else ("TC-100", "CTN", "PCS", "600", "", "", "")
              for r in sm.PACK_LEVELS]
    path = sm.write_workbook(tmp_path / "m2.xlsx", {**sm.SHEETS, "PackLevels": levels})
    v = client.post(f"{API}/master/import", headers=H, params={"filename": "m2.xlsx"}, content=path.read_bytes())
    assert client.post(f"{API}/master/versions/{v.json()['id']}/activate", headers=H).status_code == 200
    x = export(client, "warehouse-packs").json()
    ws = load_workbook(io.BytesIO(client.get(f"{API}/exports/{x['id']}/file").content)).active
    assert (ws["F2"].value, ws["G2"].value, ws["F3"].value) == (1, "CTN", 200)  # 1000 per carton, not 600


def test_conversion_problem_fails_the_export_and_writes_nothing(client, settings, approved):
    t = {"name": "cartons-only", "format": "csv", "columns": [
        {"type": "field", "heading": "SKU", "source": "skuKey"},
        {"type": "quantity", "heading": "Cartons", "uomHeading": "UOM", "policy": {"kind": "fixed", "uom": "CTN"}}]}
    tid = client.post(f"{API}/export-templates", headers=H, json=t).json()["id"]
    r = client.post(f"{API}/exports", headers=H, json={"template_id": tid})
    assert r.status_code == 422
    probs = r.json()["problems"]
    assert next((p["document_id"], p["line_no"], p["code"]) for p in probs) == (approved, 1, "NON_WHOLE_CONVERSION")
    assert {p["line_no"] for p in probs} == {1, 2, 3}
    assert client.get(f"{API}/exports").json() == []
    assert not settings.exports_dir.exists() or not any(settings.exports_dir.iterdir())


def test_only_approved_orders_unless_an_explicit_logged_test_export(client, settings, tmp_path, approved):
    pdf = write_po(tmp_path / "p2.pdf", po_number="T-2002")
    d2 = upload(client, pdf, test_mode=False).json()["id"]
    run_worker(settings)
    # the filter only ever selects approved orders
    assert [c["document_id"] for c in client.get(f"{API}/exports/candidates").json()] == [approved]
    assert client.get(f"{API}/exports/candidates", params={"customer": "NOPE"}).json() == []
    assert export(client, "erp-order-lines", customer="NOPE").status_code == 409
    r = export(client, "erp-order-lines", document_ids=[approved, d2])
    assert r.status_code == 409 and "not approved" in r.json()["detail"]
    r = export(client, "erp-order-lines", document_ids=[d2], include_unapproved=True)
    assert r.status_code == 409 and "reason" in r.json()["detail"]
    assert export(client, "erp-order-lines", include_unapproved=True, reason="x").status_code == 409  # no ids
    r = export(client, "erp-order-lines", document_ids=[approved, d2], include_unapproved=True,
               reason="checking the ERP layout")
    assert r.status_code == 201, r.text
    x = r.json()
    assert x["include_unapproved"] and x["file_name"].endswith("_TEST.csv") and x["reason"]
    rows = list(csv.DictReader(io.StringIO(client.get(f"{API}/exports/{x['id']}/file").content.decode("utf-8-sig"))))
    assert len(rows) == 6 and {r["WATERMARK"] for r in rows} == {"TEST EXPORT - NOT APPROVED"}
    # rejected orders are never exported
    rev = order(client, d2)["extraction_id"]
    client.post(f"{API}/documents/{d2}/reject", headers=H, json={"revision": rev, "reason": "duplicate"})
    r = export(client, "erp-order-lines", document_ids=[d2], include_unapproved=True, reason="x")
    assert r.status_code == 409 and "rejected" in r.json()["detail"]


def test_exports_the_corrected_approved_revision(client, settings, tmp_path):
    setup_customer(client, tmp_path)
    d = upload(client, write_po(tmp_path / "p.pdf"), test_mode=False).json()["id"]
    run_worker(settings)
    o = correct(client, d, [{"op": "setLine", "line": "r1", "field": "quantity", "value": "1100"},
                            {"op": "setLine", "line": "r2", "field": "quantity", "value": "900"}]).json()
    client.post(f"{API}/documents/{d}/approve", headers=H, json={"revision": o["extraction_id"]})
    x = export(client, "erp-order-lines").json()
    assert x["extraction_ids"] == [o["extraction_id"]]
    rows = list(csv.DictReader(io.StringIO(client.get(f"{API}/exports/{x['id']}/file").content.decode("utf-8-sig"))))
    assert [r["Qty"] for r in rows] == ["1100", "900", "500"]


def test_template_versions_are_immutable(client, settings):
    v1 = client.get(f"{API}/export-templates/{templates(client)['erp-order-lines']['id']}").json()
    body = v1["template"]
    r = client.post(f"{API}/export-templates", headers=H, json=body)
    assert r.status_code == 409 and "exactly this content" in r.json()["detail"]
    r = client.post(f"{API}/export-templates", headers=H, json={**body, "csv": {"delimiter": ";"}})
    assert r.status_code == 201 and r.json()["version"] == 2
    assert client.get(f"{API}/export-templates/{v1['id']}").json()["status"] == "retired"
    r = client.post(f"{API}/exports", headers=H, json={"template_id": v1["id"]})
    assert r.status_code == 409 and "retired" in r.json()["detail"]
    bad = client.post(f"{API}/export-templates", headers=H, json={**body, "format": "pdf"})
    assert bad.status_code == 409 and "invalid template" in bad.json()["detail"]
    v = client.post(f"{API}/export-templates/validate", headers=H, json={**body, "columns": []}).json()
    assert not v["valid"] and v["problems"][0]["path"] == "/columns"
    con = connect(settings.db_path)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("UPDATE export_templates SET template_json = '{}' WHERE id = ?", (v1["id"],))
    assert "properties" in client.get(f"{API}/export-templates/schema").json()
