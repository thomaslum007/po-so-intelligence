"""Phase 2: profile lifecycle (§8.1), versioned master data (§14) and customer pack overrides (§12.3).
Synthetic data only (TESTCO profile, tests/fixtures/synthetic_master.py)."""

from __future__ import annotations

import json
import sqlite3

import pytest
import synthetic_master as sm
from conftest import FIXTURES, H, run_worker, upload

from po_server.db import connect

API = "/api/v1"


def profile_ids(client, code="TESTCO") -> list[int]:
    return [p["id"] for p in client.get(f"{API}/customers/{code}/profiles").json()]


def act(client, pid, action, note=None):
    return client.post(f"{API}/profiles/{pid}/{action}", headers=H, json={"note": note} if note else None)


def approve(client, pid):
    for a in ("start-testing", "submit-approval", "approve"):
        r = act(client, pid, a)
        assert r.status_code == 200, r.text
    return r.json()


def import_master(client, tmp_path, sheets=None, name="master.xlsx"):
    path = sm.write_workbook(tmp_path / name, sheets)
    return client.post(f"{API}/master/import", headers=H, params={"filename": name}, content=path.read_bytes())


# --- profiles ------------------------------------------------------------------------------------------------


def test_imported_file_is_always_a_draft(client):
    (p,) = client.get(f"{API}/customers/TESTCO/profiles").json()
    assert p["status"] == "draft" and not p["is_active"] and p["source"] == "TESTCO/v1.json"


def test_lifecycle_order_is_enforced(client):
    (pid,) = profile_ids(client)
    r = act(client, pid, "approve")
    assert r.status_code == 409 and "needs pendingApproval" in r.json()["detail"]
    assert act(client, pid, "submit-approval").status_code == 409
    assert act(client, pid, "start-testing").json()["status"] == "testing"
    assert act(client, pid, "withdraw").json()["status"] == "draft"
    assert act(client, pid, "bogus").status_code == 422
    p = approve(client, pid)
    assert p["status"] == "approved" and p["is_active"] and p["approved_by"]
    c = {x["code"]: x for x in client.get(f"{API}/customers").json()}["TESTCO"]
    assert c["active_profile"]["id"] == pid


def test_approved_profile_cannot_change_and_edits_make_new_versions(client):
    (pid,) = profile_ids(client)
    approve(client, pid)
    body = client.get(f"{API}/profiles/{pid}").json()["profile"]
    r = client.put(f"{API}/profiles/{pid}", headers=H, json={"profile": body})
    assert r.status_code == 409 and "create a new version" in r.json()["detail"]
    # database trigger as a second line of defence
    con = connect(client.app.state.settings.db_path)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        con.execute("UPDATE customer_profiles SET profile_json = '{}' WHERE id = ?", (pid,))
    v2 = client.post(f"{API}/customers/TESTCO/profiles", headers=H, json={"based_on_id": pid, "note": "x"}).json()
    assert (v2["version"], v2["status"], v2["based_on_id"]) == (2, "draft", pid)
    assert v2["profile"]["profileVersion"] == 2 and v2["profile"]["status"] == "draft"


def test_edit_draft_with_validation_and_stale_check(client):
    (pid,) = profile_ids(client)
    p = client.get(f"{API}/profiles/{pid}").json()
    body = p["profile"]
    body["customerName"] = "Renamed synthetic customer"
    r = client.put(f"{API}/profiles/{pid}", headers=H, json={"profile": body, "expected_sha256": p["sha256"]})
    assert r.status_code == 200 and r.json()["profile"]["customerName"] == "Renamed synthetic customer"
    # the old hash is stale now
    r = client.put(f"{API}/profiles/{pid}", headers=H, json={"profile": body, "expected_sha256": p["sha256"]})
    assert r.status_code == 409 and "reload" in r.json()["detail"]
    bad = {**body, "lineTable": {"eval": "x"}}
    r = client.put(f"{API}/profiles/{pid}", headers=H, json={"profile": bad})
    assert r.status_code == 409 and "invalid" in r.json()["detail"]
    other = {**body, "customerCode": "OTHER"}
    assert client.put(f"{API}/profiles/{pid}", headers=H, json={"profile": other}).status_code == 409
    # editing a testing version sends it back to draft
    act(client, pid, "start-testing")
    assert client.put(f"{API}/profiles/{pid}", headers=H, json={"profile": body}).json()["status"] == "draft"


def test_validate_endpoint_lists_problems(client):
    good = json.loads((FIXTURES / "profiles" / "TESTCO" / "v1.json").read_text(encoding="utf-8"))
    assert client.post(f"{API}/profiles/validate", headers=H, json=good).json() == {"valid": True, "problems": []}
    r = client.post(f"{API}/profiles/validate", headers=H, json={**good, "lineTable": {"eval": "x"}}).json()
    assert not r["valid"] and r["problems"] and all(p["path"].startswith("/") for p in r["problems"])
    assert "properties" in client.get(f"{API}/profiles/schema").json()


def test_approving_a_new_version_retires_the_old_one_and_rollback(client):
    (v1,) = profile_ids(client)
    approve(client, v1)
    v2 = client.post(f"{API}/customers/TESTCO/profiles", headers=H, json={"based_on_id": v1}).json()["id"]
    approve(client, v2)
    p1, p2 = (client.get(f"{API}/profiles/{i}").json() for i in (v1, v2))
    assert (p1["status"], p1["is_active"], p2["status"], p2["is_active"]) == ("retired", False, "approved", True)
    r = act(client, v1, "rollback", note="v2 broke something")
    assert r.json()["status"] == "approved" and r.json()["is_active"]
    assert client.get(f"{API}/profiles/{v2}").json()["status"] == "retired"
    # a version that was never approved cannot be rolled back to
    v3 = client.post(f"{API}/customers/TESTCO/profiles", headers=H, json={"based_on_id": v1}).json()["id"]
    assert act(client, v3, "rollback").status_code == 409
    actions = [e["action"] for e in client.get(f"{API}/audit", params={"entity": "customer_profile"}).json()]
    assert "profile.rollback" in actions and "profile.approve" in actions
    approve_ev = next(e for e in client.get(f"{API}/audit").json() if e["action"] == "profile.approve")
    assert approve_ev["detail"]["regression"] == "no regression corpus for this customer"


def test_retiring_the_active_version_stops_production_uploads(client, po_pdf):
    (pid,) = profile_ids(client)
    approve(client, pid)
    act(client, pid, "retire")
    assert upload(client, po_pdf, test_mode=False).status_code == 409
    assert upload(client, po_pdf, test_mode=True).status_code == 201


def test_test_mode_can_pick_a_version(client, po_pdf):
    (v1,) = profile_ids(client)
    v2 = client.post(f"{API}/customers/TESTCO/profiles", headers=H, json={"based_on_id": v1}).json()["id"]
    r = client.post(f"{API}/documents/upload", headers=H, content=po_pdf.read_bytes(),
                    params={"customer_code": "TESTCO", "filename": "a.pdf", "test_mode": "true", "profile_id": v1})
    assert r.json()["profile_version"] == 1
    assert upload(client, po_pdf).json()["profile_version"] == 2  # default: newest
    r = client.post(f"{API}/documents/upload", headers=H, content=po_pdf.read_bytes(),
                    params={"customer_code": "TESTCO", "filename": "a.pdf", "test_mode": "false", "profile_id": v1})
    assert r.status_code == 409
    assert v2


def test_create_customer_and_first_version(client):
    assert client.post(f"{API}/customers", headers=H, json={"code": "NEWCO", "name": "Synthetic"}).status_code == 201
    assert client.post(f"{API}/customers", headers=H, json={"code": "NEWCO"}).status_code == 409
    assert client.post(f"{API}/customers", headers=H, json={"code": "bad code"}).status_code == 422
    body = json.loads((FIXTURES / "profiles" / "TESTCO" / "v1.json").read_text(encoding="utf-8"))
    body = {**body, "customerCode": "NEWCO", "profileVersion": 7, "status": "approved"}
    p = client.post(f"{API}/customers/NEWCO/profiles", headers=H, json={"profile": body}).json()
    assert (p["version"], p["status"]) == (1, "draft")  # number assigned, status forced


# --- master data ---------------------------------------------------------------------------------------------


def test_master_import_activate_and_browse(client, tmp_path):
    r = import_master(client, tmp_path)
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["status"] == "draft" and v["counts"]["variants"] == 8 and v["error_count"] == 0
    assert client.post(f"{API}/master/versions/{v['id']}/activate", headers=H).json()["status"] == "active"
    rows = client.get(f"{API}/master/versions/{v['id']}/variants", params={"q": "2038-"}).json()
    assert rows["total"] == 5 and rows["rows"][0]["sellable_uoms"] == ["BOX100", "CTN"]
    lv = client.get(f"{API}/master/versions/{v['id']}/pack-levels").json()["rows"]
    assert {(x["item"], x["from_uom"], x["factor"]) for x in lv} >= {("2038", "PALLET", "40")}
    uoms = client.get(f"{API}/master/versions/{v['id']}/uoms").json()["rows"]
    assert {u["code"] for u in uoms if u["is_base"]} == {"PCS", "KG"}
    # a second import, activated, retires the first
    v2 = import_master(client, tmp_path, name="m2.xlsx").json()
    client.post(f"{API}/master/versions/{v2['id']}/activate", headers=H)
    assert client.get(f"{API}/master/versions/{v['id']}").json()["status"] == "retired"
    assert client.post(f"{API}/master/versions/{v2['id']}/activate", headers=H).status_code == 409


def test_invalid_master_is_kept_with_problems_and_cannot_be_activated(client, tmp_path):
    s = dict(sm.SHEETS)
    s["PackLevels"] = [*sm.PACK_LEVELS, ("2038", "CTN", "PCS", "900", "", "", "")]
    v = import_master(client, tmp_path, s).json()
    assert v["status"] == "invalid" and v["error_count"] == 1
    assert v["problems"][0]["code"] == "INCONSISTENT_CONVERSION"
    assert client.get(f"{API}/master/versions/{v['id']}/pack-levels").json()["total"] == 0
    r = client.post(f"{API}/master/versions/{v['id']}/activate", headers=H)
    assert r.status_code == 409


def test_master_import_rejects_non_workbooks(client, tmp_path):
    r = client.post(f"{API}/master/import", headers=H, params={"filename": "x.xlsx"}, content=b"not a zip")
    assert r.status_code == 415
    r = client.post(f"{API}/master/import", headers=H, params={"filename": "x.xlsx"}, content=b"PK\x03\x04junk")
    assert r.status_code == 400 and "could not be read" in r.json()["detail"]


def test_worker_uses_the_active_master_and_records_it(client, settings, tmp_path, po_pdf):
    doc = upload(client, po_pdf).json()
    run_worker(settings)
    codes = [i["code"] for i in client.get(f"{API}/documents/{doc['id']}/issues").json()]
    assert codes == ["CHECK_NOT_EVALUATED"]  # no master yet: SKU check not evaluated
    v = import_master(client, tmp_path).json()
    client.post(f"{API}/master/versions/{v['id']}/activate", headers=H)
    client.post(f"{API}/documents/{doc['id']}/process", headers=H)
    run_worker(settings)
    assert client.get(f"{API}/documents/{doc['id']}/issues").json() == []
    con = connect(settings.db_path)
    e = con.execute("SELECT master_version_id, override_ids_json FROM extractions ORDER BY id DESC").fetchone()
    assert (e["master_version_id"], e["override_ids_json"]) == (v["id"], "[]")


def test_sku_missing_from_active_master_blocks(client, settings, tmp_path, po_pdf):
    s = dict(sm.SHEETS)
    s["Variants"] = [r for r in sm.VARIANTS if r[0] != "TC-200-L"]
    v = import_master(client, tmp_path, s).json()
    client.post(f"{API}/master/versions/{v['id']}/activate", headers=H)
    doc = upload(client, po_pdf).json()
    run_worker(settings)
    d = client.get(f"{API}/documents/{doc['id']}").json()
    issues = client.get(f"{API}/documents/{doc['id']}/issues").json()
    assert d["status"] == "exception" and [(i["code"], i["line_no"]) for i in issues if i["blocking"]] == [
        ("SKU_NOT_IN_MASTER", 3)]


# --- pack overrides ------------------------------------------------------------------------------------------


@pytest.fixture
def active_master(client, tmp_path):
    v = import_master(client, tmp_path).json()
    client.post(f"{API}/master/versions/{v['id']}/activate", headers=H)
    return v["id"]


def override(client, **kw):
    body = {"item": "2038", "from_uom": "CTN", "to_uom": "BOX100", "factor": "20", "reason": "customer packs 20"}
    return client.post(f"{API}/customers/TESTCO/pack-overrides", headers=H, json={**body, **kw})


def test_override_needs_active_master(client):
    r = override(client)
    assert r.status_code == 409 and "no active master" in r.json()["detail"]


def test_override_lifecycle_and_worker_cache(client, settings, active_master):
    from po_server import master_store
    from po_server.worker import MasterCache

    o = override(client).json()
    assert (o["status"], o["factor"], o["level_version"]) == ("draft", "20", 1)
    con = connect(settings.db_path)
    cache = MasterCache(settings)
    m, vid, ids = cache.get(con)
    assert (vid, ids, m.overrides) == (active_master, [], [])  # drafts are not used
    assert client.post(f"{API}/pack-overrides/{o['id']}/approve", headers=H).json()["status"] == "approved"
    m, vid, ids = cache.get(con)
    assert ids == [o["id"]] and m.overrides[0].customer_code == "TESTCO"
    # a newer approved override for the same pair supersedes the old one
    o2 = override(client, factor="25").json()
    assert o2["level_version"] == 2
    client.post(f"{API}/pack-overrides/{o2['id']}/approve", headers=H)
    statuses = {x["id"]: x["status"] for x in client.get(f"{API}/pack-overrides").json()}
    assert statuses == {o["id"]: "retired", o2["id"]: "approved"}
    assert master_store.approved_override_ids(con) == [o2["id"]]
    assert client.post(f"{API}/pack-overrides/{o2['id']}/approve", headers=H).status_code == 409


@pytest.mark.parametrize(("kw", "msg"), [
    ({"from_uom": "CTN", "to_uom": "PCS", "factor": "2000"}, "inconsistent"),  # 10 x 100 = 1000 via BOX100
    ({"factor": "1,5"}, "exact decimal"),
    ({"factor": "0"}, "positive"),
    ({"to_uom": "DRUM"}, "not in the active master"),
    ({"item": "NOPE"}, "neither a product code nor a SKU"),
    ({"to_uom": "CTN"}, "must differ"),
])
def test_bad_overrides_are_refused(client, active_master, kw, msg):
    r = override(client, **kw)
    assert r.status_code == 409 and msg in r.json()["detail"], r.text
