"""Phase 5: suggestions, regression corpus and runs, the approval gate, teach by clicking. Synthetic data only."""

from __future__ import annotations

import pytest
from conftest import H, run_worker, upload, write_po
from test_review import correct, order, setup_customer

API = "/api/v1"
LINES = [("TC-100", "S", "1,200"), ("TC-100", "M", "800"), ("TC-200", "LG", "500")]  # "LG" is not in the dictionary


def act(client, pid, action):
    return client.post(f"{API}/profiles/{pid}/{action}", headers=H, json={})


def to_pending(client, pid):
    for a in ("start-testing", "submit-approval"):
        assert act(client, pid, a).status_code == 200


@pytest.fixture
def approved_lg(client, settings, tmp_path):
    """An approved order on which the reviewer corrected size LG -> L."""
    setup_customer(client, tmp_path)
    d = upload(client, write_po(tmp_path / "lg.pdf", lines=LINES), test_mode=False).json()["id"]
    run_worker(settings)
    assert [i["code"] for i in order(client, d)["issues"] if i["blocking"]] == ["UNKNOWN_DICTIONARY_VALUE"]
    o = correct(client, d, [{"op": "setLine", "line": "r3", "field": "size", "value": "L"}], reason="LG means L").json()
    r = client.post(f"{API}/documents/{d}/approve", headers=H, json={"revision": o["extraction_id"]})
    assert r.status_code == 200, r.text
    return d


def v1(client):
    return client.get(f"{API}/customers/TESTCO/profiles").json()[-1]["id"]


def test_correction_to_approved_version_via_regression_and_rollback(client, settings, approved_lg):
    # 1. the confirmed correction became a suggestion, not a profile change
    (s,) = client.get(f"{API}/suggestions", params={"customer": "TESTCO"}).json()
    assert (s["kind"], s["target"], s["key"], s["value"], s["status"]) == ("dictionaryEntry", "size", "LG", "L", "open")
    ev = client.get(f"{API}/suggestions/{s['id']}").json()["evidence"]
    assert [(e["document_id"], e["source"], e["detail"]["lines"]) for e in ev] == [(approved_lg, "approval", ["r3"])]
    first = v1(client)
    assert "LG" not in client.get(f"{API}/profiles/{first}").json()["profile"]["dictionaries"]["size"]

    # 2. the approved order is the first corpus document
    e = client.post(f"{API}/customers/TESTCO/corpus", headers=H, json={"document_id": approved_lg})
    assert e.status_code == 201, e.text
    assert (e.json()["source"], e.json()["truth_status"], e.json()["lines"]) == ("approvedOrder", "verified", 3)
    truth = client.get(f"{API}/corpus/{e.json()['id']}/truth").json()
    assert truth["lines"][2] == {"productCode": "TC-200", "size": "L", "quantity": "500", "uom": "PCS"}

    # 3. approving the suggestion creates a draft version (never applied to the approved one)
    r = client.post(f"{API}/customers/TESTCO/suggestions/apply", headers=H, json={"ids": [s["id"]]})
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert (v2["status"], v2["version"], v2["based_on_id"]) == ("draft", 2, first)
    assert v2["profile"]["dictionaries"]["size"]["LG"] == "L"
    assert client.get(f"{API}/suggestions/{s['id']}").json()["result_profile_id"] == v2["id"]
    diff = client.get(f"{API}/profiles/{v2['id']}/diff", params={"other": first}).json()
    assert diff == [{"path": "/dictionaries/size/LG", "change": "added", "old": None, "new": "L"}]

    # 4. the gate: no run yet -> refused
    to_pending(client, v2["id"])
    r = act(client, v2["id"], "approve")
    assert r.status_code == 409 and "regression corpus" in r.json()["detail"]
    assert client.get(f"{API}/profiles/{v2['id']}/gate").json()["ok"] is False

    # 5. run it: v2 reads line 3 right where v1 missed it; no regressions -> approvable
    run = client.post(f"{API}/profiles/{v2['id']}/regression-run", headers=H).json()
    assert (run["status"], run["baseline_profile_id"], run["corpus_entries"]) == ("queued", first, 1)
    run_worker(settings)
    run = client.get(f"{API}/regression-runs/{run['id']}").json()
    assert run["status"] == "done", run["error"]
    sm = run["summary"]
    assert (sm["regressions"], sm["errors"], sm["candidate"]["line_fields_correct"],
            sm["baseline"]["line_fields_correct"]) == (0, 0, 12, 8)  # 3 lines x 4 fields; v1 misses line 3
    assert {c["kind"] for c in run["results"][0]["changes"]} == {"improvement"}
    assert client.get(f"{API}/profiles/{v2['id']}/gate").json() == {
        "ok": True, "detail": f"regression run {run['id']} passed (0 regression(s), all explained)"}
    assert act(client, v2["id"], "approve").status_code == 200
    ap = next(e for e in client.get(f"{API}/audit").json() if e["action"] == "profile.approve")
    assert ap["detail"]["regression_run"] == run["id"]

    # 6. a new upload with "LG" now needs no correction
    d2 = upload(client, write_po(settings.data_dir.parent / "lg2.pdf", po_number="T-1002", lines=LINES),
                test_mode=False).json()["id"]
    run_worker(settings)
    assert [i for i in order(client, d2)["issues"] if i["blocking"]] == []

    # 7. rollback works
    assert act(client, first, "rollback").status_code == 200
    c = next(x for x in client.get(f"{API}/customers").json() if x["code"] == "TESTCO")
    assert c["active_profile"]["id"] == first


def test_regressions_must_be_explained_and_runs_go_stale(client, settings, approved_lg):
    client.post(f"{API}/customers/TESTCO/corpus", headers=H, json={"document_id": approved_lg})
    first = v1(client)
    bad = client.post(f"{API}/customers/TESTCO/profiles", headers=H, json={"based_on_id": first}).json()
    p = bad["profile"]
    p["dictionaries"]["size"] = {"S": "S", "M": "L", "L": "L", "LG": "L"}  # M wrongly read as L
    upd = client.put(f"{API}/profiles/{bad['id']}", headers=H, json={"profile": p, "expected_sha256": bad["sha256"]})
    assert upd.status_code == 200
    to_pending(client, bad["id"])
    rid = client.post(f"{API}/profiles/{bad['id']}/regression-run", headers=H).json()["id"]
    run_worker(settings)
    run = client.get(f"{API}/regression-runs/{rid}").json()
    regs = [c["key"] for it in run["results"] for c in it["changes"] if c["kind"] == "regression"]
    assert regs and all(k.startswith(f"{run['results'][0]['entry_id']}:") for k in regs)
    r = act(client, bad["id"], "approve")
    assert r.status_code == 409 and "unexplained regression" in r.json()["detail"]
    assert client.post(f"{API}/regression-runs/{rid}/explain", headers=H,
                       json={"key": regs[0], "reason": " "}).status_code == 409
    assert client.post(f"{API}/regression-runs/{rid}/explain", headers=H,
                       json={"key": "nope", "reason": "x"}).status_code == 409
    for k in regs:
        assert client.post(f"{API}/regression-runs/{rid}/explain", headers=H,
                           json={"key": k, "reason": "the customer now prints M for L"}).status_code == 200
    assert client.get(f"{API}/profiles/{bad['id']}/gate").json()["ok"] is True
    # changing the corpus makes the run stale
    pdf = write_po(settings.data_dir.parent / "x.pdf", po_number="T-9")
    d = upload(client, pdf, test_mode=False).json()["id"]
    run_worker(settings)
    r = client.post(f"{API}/customers/TESTCO/corpus", headers=H, json={"document_id": d})
    assert r.status_code == 409 and "truth file" in r.json()["detail"]  # not approved
    truth = {"document": "x", "customer": "TESTCO", "status": "draft", "labelledBy": "test",
             "header": {"poNumber": "T-9"}, "lines": []}
    assert client.post(f"{API}/customers/TESTCO/corpus", headers=H,
                       json={"document_id": d, "truth": truth}).status_code == 201
    assert client.get(f"{API}/regression-runs/{rid}").json()["corpus_current"] is False
    assert act(client, bad["id"], "approve").status_code == 409


def test_corpus_entries_are_immutable_and_retired(client, settings, approved_lg):
    e = client.post(f"{API}/customers/TESTCO/corpus", headers=H, json={"document_id": approved_lg}).json()
    assert client.post(f"{API}/customers/TESTCO/corpus", headers=H,
                       json={"document_id": approved_lg}).status_code == 409  # already in
    assert client.post(f"{API}/corpus/{e['id']}/retire", headers=H, json={}).json()["status"] == "retired"
    assert client.get(f"{API}/customers/TESTCO/corpus").json() == []
    assert len(client.get(f"{API}/customers/TESTCO/corpus", params={"include_retired": True}).json()) == 1
    r = client.post(f"{API}/profiles/{v1(client)}/regression-run", headers=H)
    assert r.status_code == 409 and "no regression corpus" in r.json()["detail"]
    import sqlite3

    from po_server.db import connect

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connect(settings.db_path).execute("UPDATE regression_corpus SET truth_json = '{}'")


def test_reject_suggestion_needs_reason_and_stays_rejected(client, settings, approved_lg):
    (s,) = client.get(f"{API}/suggestions").json()
    assert client.post(f"{API}/suggestions/{s['id']}/reject", headers=H, json={}).status_code == 409
    r = client.post(f"{API}/suggestions/{s['id']}/reject", headers=H, json={"reason": "LG is a different size"})
    assert r.json()["status"] == "rejected"
    r = client.post(f"{API}/customers/TESTCO/suggestions/apply", headers=H, json={"ids": [s["id"]]})
    assert r.status_code == 409
    # the same correction on another order adds evidence to the rejected suggestion; nothing new is opened
    d = upload(client, write_po(settings.data_dir.parent / "b.pdf", po_number="T-2", lines=LINES),
               test_mode=False).json()["id"]
    run_worker(settings)
    o = correct(client, d, [{"op": "setLine", "line": "r3", "field": "size", "value": "L"}]).json()
    client.post(f"{API}/documents/{d}/approve", headers=H, json={"revision": o["extraction_id"]})
    assert client.get(f"{API}/suggestions").json() == []
    assert client.get(f"{API}/suggestions/{s['id']}").json()["evidence_count"] == 2


def test_teach_by_clicking(client, settings, tmp_path):
    setup_customer(client, tmp_path)
    d = upload(client, write_po(tmp_path / "t.pdf", po_number="T-7777"), test_mode=False).json()["id"]
    run_worker(settings)
    rev = order(client, d)["extraction_id"]
    # the PO number value sits at x 110 on the "PO NO." line; its label is already known -> region suggestion
    r = client.post(f"{API}/documents/{d}/teach", headers=H, json={
        "revision": rev, "field": "poNumber", "page": 1, "x0": 105, "top": 60, "x1": 170, "bottom": 80})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["revision"] and out["suggestion"]["kind"] == "headerRegion"
    o = order(client, d)
    cell = o["header"]["cells"]["poNumber"]
    assert cell["value"] == "T-7777" and cell["edit"]["reason"].startswith("taught")
    ev = client.get(f"{API}/suggestions/{out['suggestion']['id']}").json()["evidence"]
    assert ev[0]["source"] == "teach" and ev[0]["detail"]["text_in_box"] == "T-7777"
    # a field this profile does not read yet: no correction, a label suggestion that adds the field
    r = client.post(f"{API}/documents/{d}/teach", headers=H, json={
        "revision": o["extraction_id"], "field": "delivery", "page": 1, "x0": 105, "top": 75, "x1": 170,
        "bottom": 95}).json()
    assert r["revision"] is None and r["suggestion"]["kind"] == "headerAlias" and r["suggestion"]["key"] == "DATE"
    # an empty box
    r = client.post(f"{API}/documents/{d}/teach", headers=H, json={
        "revision": o["extraction_id"], "field": "poNumber", "page": 1, "x0": 400, "top": 400, "x1": 450,
        "bottom": 420})
    assert r.status_code == 409 and "no text" in r.json()["detail"]


def test_correction_history_across_documents(client, approved_lg):
    rows = client.get(f"{API}/corrections", params={"customer": "TESTCO"}).json()
    assert [(r["document_id"], r["field"], r["old_raw"], r["new_raw"]) for r in rows] == [
        (approved_lg, "size", "LG", "L")]
