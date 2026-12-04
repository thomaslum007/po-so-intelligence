"""Phase 3: corrections, revisions, approval and rejection through the API. Synthetic data only."""

from __future__ import annotations

import sqlite3

import pytest
import synthetic_master as sm
from conftest import H, run_worker, upload, write_po
from fastapi.testclient import TestClient

from po_server.app import create_app
from po_server.db import connect

API = "/api/v1"


def setup_customer(client, tmp_path):
    pid = client.get(f"{API}/customers/TESTCO/profiles").json()[0]["id"]
    for a in ("start-testing", "submit-approval", "approve"):
        client.post(f"{API}/profiles/{pid}/{a}", headers=H)
    path = sm.write_workbook(tmp_path / "m.xlsx")
    v = client.post(f"{API}/master/import", headers=H, params={"filename": "m.xlsx"}, content=path.read_bytes())
    client.post(f"{API}/master/versions/{v.json()['id']}/activate", headers=H)


@pytest.fixture
def doc(client, settings, tmp_path, po_pdf):
    setup_customer(client, tmp_path)
    d = upload(client, po_pdf, test_mode=False).json()
    run_worker(settings)
    return d["id"]


def order(client, doc_id):
    return client.get(f"{API}/documents/{doc_id}/order").json()


def correct(client, doc_id, changes, revision=None, reason=None):
    rev = revision if revision is not None else order(client, doc_id)["extraction_id"]
    return client.post(f"{API}/documents/{doc_id}/corrections", headers=H,
                       json={"revision": rev, "reason": reason, "changes": changes})


def test_processed_order_has_keys_reconciliation_and_is_correctable(client, doc):
    o = order(client, doc)
    assert [ln["key"] for ln in o["lines"]] == ["r1", "r2", "r3"]
    assert (o["kind"], o["is_current"], o["correctable"], o["decision"]) == ("process", True, True, None)
    assert {r["check"]: r["status"] for r in o["reconciliation"]} == {"columnTotal": "ok", "skuMaster": "ok"}


def test_correction_creates_a_revision_and_is_recorded(client, doc):
    first = order(client, doc)
    r = correct(client, doc, [{"op": "setLine", "line": "r3", "field": "size", "value": "M"}], reason="misread")
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["kind"] == "review" and o["parent_extraction_id"] == first["extraction_id"]
    assert o["lines"][2]["sku_key"] == "TC-200-M"
    cell = o["lines"][2]["cells"]["size"]
    assert cell["edit"]["original_raw"] == "L" and cell["edit"]["reason"] == "misread"
    assert [(i["code"], i["line_no"]) for i in o["issues"] if i["blocking"]] == [("SKU_NOT_IN_MASTER", 3)]
    assert client.get(f"{API}/documents/{doc}").json()["status"] == "exception"
    (c,) = client.get(f"{API}/documents/{doc}/corrections").json()
    assert (c["op"], c["line_key"], c["field"], c["old_raw"], c["new_raw"]) == ("setLine", "r3", "size", "L", "M")
    # the earlier revision is still there, unchanged
    old = client.get(f"{API}/documents/{doc}/order", params={"extraction_id": first["extraction_id"]}).json()
    assert old["lines"][2]["sku_key"] == "TC-200-L" and not old["is_current"]
    assert [r["kind"] for r in client.get(f"{API}/documents/{doc}/revisions").json()] == ["review", "process"]
    # corrections accumulate: fixing it back gives a clean order again
    o = correct(client, doc, [{"op": "setLine", "line": "r3", "field": "size", "value": "L"}]).json()
    assert o["issues"] == [] and o["lines"][2]["cells"]["size"]["edit"]["original_raw"] == "L"


def test_stale_revision_and_bad_changes_are_refused(client, doc):
    first = order(client, doc)["extraction_id"]
    correct(client, doc, [{"op": "setLine", "line": "r1", "field": "quantity", "value": "1300"}])
    r = correct(client, doc, [{"op": "setLine", "line": "r1", "field": "quantity", "value": "1"}], revision=first)
    assert r.status_code == 409 and "reload" in r.json()["detail"]
    for change, msg in [
        ({"op": "setLine", "line": "r1", "field": "baseQuantity", "value": "5"}, "recompute"),
        ({"op": "setLine", "line": "r1", "field": "skuKey", "value": "X"}, "recompute"),
        ({"op": "setLine", "line": "r9", "field": "size", "value": "S"}, "not in revision"),
        ({"op": "setHeader", "field": "nonsense", "value": "1"}, "not a header field"),
    ]:
        r = correct(client, doc, [change])
        assert r.status_code == 409 and msg in r.json()["detail"], (change, r.text)


def test_bulk_add_and_delete_in_one_revision(client, doc):
    before = len(client.get(f"{API}/documents/{doc}/revisions").json())
    o = correct(client, doc, [
        {"op": "addLine", "after": "r1", "cells": {"productCode": "TC-100", "size": "M", "quantity": "100"}},
        {"op": "deleteLine", "line": "r2"},
        {"op": "setLine", "line": "r1", "field": "quantity", "value": "1100"},
    ], reason="re-keyed from fax").json()
    assert [(ln["key"], ln["sku_key"], ln["ordered_quantity"]) for ln in o["lines"]] == [
        ("r1", "TC-100-S", "1100"), ("a1", "TC-100-M", "100"), ("r3", "TC-200-L", "500")]
    assert len(client.get(f"{API}/documents/{doc}/revisions").json()) == before + 1
    # 1100 + 100 + 500 = 1700 vs printed 2500
    assert {r["check"]: r["status"] for r in o["reconciliation"]}["columnTotal"] == "mismatch"
    # a deleted line cannot be edited any more; an added line can
    assert correct(client, doc, [{"op": "setLine", "line": "r2", "field": "size", "value": "S"}]).status_code == 409
    assert correct(client, doc, [{"op": "setLine", "line": "a1", "field": "quantity", "value": "900"}]).json()[
        "issues"] == []  # 1100 + 900 + 500 = 2500 again


def test_approval_rules_and_snapshot(client, settings, doc):
    o = correct(client, doc, [{"op": "setLine", "line": "r1", "field": "quantity", "value": "1"}]).json()
    r = client.post(f"{API}/documents/{doc}/approve", headers=H, json={"revision": o["extraction_id"]})
    assert r.status_code == 409 and "blocking" in r.json()["detail"] and "PO_ALLOW_BLOCKING_OVERRIDE" in r.json()[
        "detail"]
    o = correct(client, doc, [{"op": "setLine", "line": "r1", "field": "quantity", "value": "1200"}]).json()
    r = client.post(f"{API}/documents/{doc}/approve", headers=H, json={"revision": o["extraction_id"]})
    assert r.status_code == 200, r.text
    d = r.json()["decision"]
    assert d["decision"] == "approved" and d["extraction_id"] == o["extraction_id"]
    snap = d["snapshot"]
    assert snap["master_version"]["id"] and snap["profile"]["version"] == 1
    assert [(x["sku_key"], x["ordered_quantity"], x["ordered_uom"], x["base_quantity"]) for x in snap["lines"]] == [
        ("TC-100-S", "1200", "PCS", "1200"), ("TC-100-M", "800", "PCS", "800"), ("TC-200-L", "500", "PCS", "500")]
    assert client.get(f"{API}/documents/{doc}").json()["status"] == "approved"
    # immutable afterwards
    rev = o["extraction_id"]
    assert correct(client, doc, [{"op": "deleteLine", "line": "r1"}], revision=rev).status_code == 409
    assert client.post(f"{API}/documents/{doc}/process", headers=H).status_code == 409
    assert client.post(f"{API}/documents/{doc}/reject", headers=H,
                       json={"revision": rev, "reason": "x"}).status_code == 409
    con = connect(settings.db_path)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("UPDATE documents SET status = 'exception' WHERE id = ?", (doc,))


def test_test_mode_results_cannot_be_approved(client, settings, tmp_path, po_pdf):
    setup_customer(client, tmp_path)
    d = upload(client, po_pdf, test_mode=True).json()
    run_worker(settings)
    rev = order(client, d["id"])["extraction_id"]
    r = client.post(f"{API}/documents/{d['id']}/approve", headers=H, json={"revision": rev})
    assert r.status_code == 409 and "test-mode" in r.json()["detail"]


def test_override_needs_the_setting_and_a_reason(settings, tmp_path, po_pdf):
    s = settings.model_copy(update={"allow_blocking_override": True})
    with TestClient(create_app(s), base_url="http://127.0.0.1") as client:
        setup_customer(client, tmp_path)
        d = upload(client, po_pdf, test_mode=False).json()
        run_worker(s)
        o = correct(client, d["id"], [{"op": "setLine", "line": "r1", "field": "quantity", "value": "1"}]).json()
        rev = o["extraction_id"]
        r = client.post(f"{API}/documents/{d['id']}/approve", headers=H, json={"revision": rev})
        assert r.status_code == 409 and "needs a reason" in r.json()["detail"]
        r = client.post(f"{API}/documents/{d['id']}/approve", headers=H,
                        json={"revision": rev, "reason": "customer confirmed by phone"})
        assert r.status_code == 200
        dec = r.json()["decision"]
        assert dec["reason"] == "customer confirmed by phone"
        assert [i["code"] for i in dec["overridden_issues"]] == ["COLUMN_TOTAL_MISMATCH"]


def test_reject_needs_a_reason(client, doc):
    rev = order(client, doc)["extraction_id"]
    assert client.post(f"{API}/documents/{doc}/reject", headers=H, json={"revision": rev}).status_code == 409
    r = client.post(f"{API}/documents/{doc}/reject", headers=H, json={"revision": rev, "reason": "duplicate"})
    assert r.json()["decision"]["decision"] == "rejected"
    assert client.get(f"{API}/documents/{doc}").json()["status"] == "rejected"


def test_reprocessing_starts_from_the_document_again(client, settings, doc):
    correct(client, doc, [{"op": "setLine", "line": "r3", "field": "size", "value": "M"}])
    client.post(f"{API}/documents/{doc}/process", headers=H)
    run_worker(settings)
    o = order(client, doc)
    assert o["kind"] == "process" and o["lines"][2]["sku_key"] == "TC-200-L"
    assert o["root_extraction_id"] == o["extraction_id"]


def test_extraction_without_raw_data_must_be_reprocessed(client, settings, doc):
    con = connect(settings.db_path)
    con.execute("UPDATE extractions SET raw_json = NULL")
    con.commit()
    assert order(client, doc)["correctable"] is False
    r = correct(client, doc, [{"op": "setLine", "line": "r3", "field": "size", "value": "M"}])
    assert r.status_code == 409 and "reprocess" in r.json()["detail"]


def test_reading_problem_is_acknowledged_after_adding_the_missed_line(client, settings, tmp_path):
    setup_customer(client, tmp_path)
    pdf = write_po(tmp_path / "late.pdf", po_number="T-3001", total="2,500", after_total=[("TC-100", "M", "50")])
    d = upload(client, pdf, test_mode=False).json()
    run_worker(settings)
    o = order(client, d["id"])
    assert [i["code"] for i in o["issues"] if i["blocking"]] == ["ROWS_AFTER_TOTAL"]
    # business checks can never be acknowledged
    r = correct(client, d["id"], [{"op": "ackIssue", "field": "COLUMN_TOTAL_MISMATCH"}], reason="x")
    assert r.status_code == 409 and "cannot be acknowledged" in r.json()["detail"]
    assert correct(client, d["id"], [{"op": "ackIssue", "field": "ROWS_AFTER_TOTAL"}]).status_code == 409  # reason
    o = correct(client, d["id"], [{"op": "ackIssue", "field": "ROWS_AFTER_TOTAL"}],
                reason="row below total is a sample request, not part of the order").json()
    (i,) = o["issues"]
    assert (i["code"], i["blocking"], i["severity"]) == ("ROWS_AFTER_TOTAL", False, "info")
    assert "acknowledged by" in i["message"] and i["evidence"]["reason"].startswith("row below total")
    rev = o["extraction_id"]
    assert client.post(f"{API}/documents/{d['id']}/approve", headers=H, json={"revision": rev}).status_code == 200
